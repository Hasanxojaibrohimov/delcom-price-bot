"""
AIDelcom V7.1 Automated Tests:
  1. RAM Optimization & Image Lookup Controls:
     - Positive LRU cache, negative query cache, negative URL cache
     - Per-host exponential backoff (30s -> 60s -> 120s ... <= 900s)
     - Parallel concurrency semaphore limit
     - CardQueueWorker cached channel photo index & telemetry
  2. Unified External AI Agent Integration & Zero-Spend Policy:
     - Preserves all 20 internal zero-token agents
     - Hard-blocks paid APIs (Anthropic/OpenAI/DeepSeek/Mistral direct)
     - Counts ONLY real verified request-response replies as connected
     - Bounded safe retries for transient failures; ZERO retries for 401/402/403/429
     - Strictly separated report (internal vs external) on hub + HTTP API
     - Preserves 0 AI token mode for ordinary product searches
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import bot
from ai_router import SmartModelRouter
from antigravity_agent import AntigravityPriceAgent
from catalog import CatalogStore, Product
from image_finder import (
    CardQueueWorker,
    ImageCandidate,
    ImageLookupCache,
    download_image_bytes,
    search_web_image_candidates,
)
from product_cards_db import ProductCardsDB
from v6.agent_hub import AIDelcomAgentHub
from v6.engine import AIDelcomV6Engine
from v6.external_agents import ExternalAgentHub


class _FakeHTTPResponse:
    def __init__(self, status: int, text_body: str = "", raw_bytes: bytes = b"", headers: dict | None = None):
        self.status = status
        self._text_body = text_body
        self._raw_bytes = raw_bytes
        self.headers = headers or {}
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def text(self, errors: str = "ignore") -> str:
        return self._text_body

    async def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            return self._raw_bytes
        return self._raw_bytes[:n]


class TestImageLookupCacheAndRAM(unittest.IsolatedAsyncioTestCase):
    def test_lru_bounds_negative_cache_and_exponential_backoff(self) -> None:
        cache = ImageLookupCache(
            max_positive=16,
            max_negative_queries=32,
            max_negative_urls=64,
            positive_ttl_s=60.0,
            negative_ttl_s=60.0,
            backoff_base_s=30.0,
            backoff_max_s=900.0,
            max_concurrency=2,
        )
        # Positive query LRU bound (max 16)
        for i in range(20):
            cache.put_query_candidates(
                f"query-{i}",
                [ImageCandidate(url=f"https://example.com/{i}.jpg", title=f"t{i}", domain="example.com", source_type="studio_catalog")],
            )
        self.assertIsNone(cache.get_query_candidates("query-0"))
        self.assertIsNone(cache.get_query_candidates("query-3"))
        self.assertIsNotNone(cache.get_query_candidates("query-19"))

        # Negative query LRU bound (max 32)
        for i in range(40):
            cache.mark_negative_query(f"miss-{i}", "empty")
        self.assertFalse(cache.is_negative_query("miss-0"))
        self.assertTrue(cache.is_negative_query("miss-39"))

        # Negative URL LRU bound (max 64)
        for i in range(70):
            cache.mark_negative_url(f"https://bad.example/{i}.jpg", "http_404")
        self.assertFalse(cache.is_negative_url("https://bad.example/0.jpg"))
        self.assertTrue(cache.is_negative_url("https://bad.example/69.jpg"))

        # Exponential backoff (30 -> 60 -> 120 ... <= 900) and reset on success
        d1 = cache.record_host_failure("yandex.com")
        d2 = cache.record_host_failure("yandex.com")
        d3 = cache.record_host_failure("yandex.com")
        self.assertEqual((d1, d2, d3), (30.0, 60.0, 120.0))
        self.assertGreater(cache.host_wait_remaining("yandex.com"), 0.0)
        cache.record_host_success("yandex.com")
        self.assertEqual(cache.host_wait_remaining("yandex.com"), 0.0)

        st = cache.stats()
        self.assertEqual(st["positive_entries"], 16)
        self.assertEqual(st["negative_query_entries"], 32)
        self.assertEqual(st["negative_url_entries"], 64)
        self.assertEqual(st["max_concurrency"], 2)

    async def test_search_cache_hit_negative_cache_and_concurrency_limit(self) -> None:
        cache = ImageLookupCache(max_concurrency=2)
        in_flight = 0
        max_seen_concurrency = 0
        calls = 0

        yandex_html = (
            '<div data-state="{&quot;initialState&quot;:{&quot;serpList&quot;:{&quot;items&quot;:{&quot;entities&quot;:'
            '{&quot;1&quot;:{&quot;origUrl&quot;:&quot;https://asus.com/img/monitor.jpg&quot;,'
            '&quot;alt&quot;:&quot;ASUS Monitor&quot;,&quot;origWidth&quot;:1200,&quot;origHeight&quot;:1200}}}}}}"></div>'
        )

        class _MockSession:
            def get(self, url, **kwargs):
                nonlocal calls
                calls += 1
                if "empty-product" in url:
                    return _FakeHTTPResponse(200, text_body="<html>no entities</html>")
                if "rate-limited" in url:
                    return _FakeHTTPResponse(429, text_body="Too Many Requests")
                return _FakeHTTPResponse(200, text_body=yandex_html)

        sess = _MockSession()
        # 1) Positive search caches result; 2nd call hits cache with 0 network calls
        c1 = await search_web_image_candidates(sess, "ASUS VG279Q", cache=cache)
        self.assertEqual(len(c1), 1)
        self.assertEqual(calls, 1)
        c2 = await search_web_image_candidates(sess, "ASUS VG279Q", cache=cache)
        self.assertEqual(len(c2), 1)
        self.assertEqual(calls, 1)  # Cached!

        # 2) Negative query cache suppresses repeat calls
        n1 = await search_web_image_candidates(sess, "empty-product-xyz", cache=cache)
        self.assertEqual(n1, [])
        self.assertEqual(calls, 2)
        n2 = await search_web_image_candidates(sess, "empty-product-xyz", cache=cache)
        self.assertEqual(n2, [])
        self.assertEqual(calls, 2)  # Negative cached!

        # 3) Semaphore caps parallel concurrency to 2
        async def _slow_task():
            nonlocal in_flight, max_seen_concurrency
            async with cache.semaphore():
                in_flight += 1
                max_seen_concurrency = max(max_seen_concurrency, in_flight)
                await asyncio.sleep(0.03)
                in_flight -= 1

        await asyncio.gather(*(_slow_task() for _ in range(6)))
        self.assertEqual(max_seen_concurrency, 2)

        # 4) 429 triggers host exponential backoff so immediate follow-up skips network
        r429 = await search_web_image_candidates(sess, "rate-limited-item", cache=cache)
        self.assertEqual(r429, [])
        self.assertGreater(cache.host_wait_remaining("yandex.com"), 0.0)
        calls_before = calls
        r_after = await search_web_image_candidates(sess, "another-uncached-item", cache=cache)
        self.assertEqual(r_after, [])
        self.assertEqual(calls, calls_before)

    async def test_download_negative_url_cache_and_worker_channel_index_cache(self) -> None:
        cache = ImageLookupCache(max_concurrency=2)
        dl_calls = 0

        class _MockDlSession:
            def get(self, url, **kwargs):
                nonlocal dl_calls
                dl_calls += 1
                return _FakeHTTPResponse(404)

        sess = _MockDlSession()
        self.assertIsNone(await download_image_bytes(sess, "https://cdn.example/missing.jpg", cache=cache))
        self.assertEqual(dl_calls, 1)
        # Second call skips HTTP due to negative URL cache
        self.assertIsNone(await download_image_bytes(sess, "https://cdn.example/missing.jpg", cache=cache))
        self.assertEqual(dl_calls, 1)

        # Worker caches channel photo index instead of re-querying SQLite on every batch
        with tempfile.TemporaryDirectory() as td:
            db = ProductCardsDB(db_path=os.path.join(td, "cards.db"), cards_dir=os.path.join(td, "cards"))
            worker = CardQueueWorker(db, max_concurrency=2, cache=cache)
            idx1 = worker._get_channel_photo_index()
            idx2 = worker._get_channel_photo_index()
            self.assertIs(idx1, idx2)
            st = worker.status_dict()
            self.assertEqual(st["max_concurrency"], 2)
            self.assertIn("cache", st)


class TestExternalAgentHubAndZeroSpend(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "state.json"))
        self.store.usd_rate = 12500.0
        self.store.markup_percent = 10.0
        self.store.auto_reply_enabled = True
        self.store.set_source_products(
            "age_xlsx",
            [
                Product("CPU-1", "Intel Core i5-12400F LGA1700", "Intel", "i5-12400F", "6C/12T", 110, "USD", "Bor", "Age Computers", "Opt", "2027-01-01", ""),
                Product("RT-1", "TP-Link Archer AX55 Wi-Fi 6 Router", "TP-Link", "AX55", "AX3000", 68, "USD", "Bor", "Delcom", "Opt", "2027-01-01", ""),
            ],
            "2027-01-01",
        )
        from smart_cache import APIGuard, SmartCacheStore

        self.guard = APIGuard(SmartCacheStore(db_path=os.path.join(self.tmpdir.name, "cache.db")))
        self.router = SmartModelRouter(guard=self.guard)
        self.v6 = AIDelcomV6Engine(self.store, data_dir=self.tmpdir.name, ai_switch=self.router.ai_switch)
        self.hub = AIDelcomAgentHub(
            store=self.store,
            v6_engine=self.v6,
            ai_router=self.router,
            antigravity_agent=AntigravityPriceAgent(store=self.store, enabled=False),
            public_base_url="https://example.test",
        )

    async def test_paid_apis_are_hard_blocked_with_zero_requests(self) -> None:
        ext = ExternalAgentHub()
        for paid_id in ("anthropic_paid_api", "openai_paid_api", "deepseek_paid_api", "mistral_paid_api"):
            res = await ext.probe_agent(paid_id, allow_external_http=True, max_retries=2)
            self.assertEqual(res.status, "blocked_paid")
            self.assertFalse(res.connected)
            self.assertEqual(res.attempts, 0)

    async def test_live_probe_retries_transient_503_and_stops_on_401_429(self) -> None:
        flaky_hits = 0
        auth_hits = 0
        rl_hits = 0

        async def _flaky_handler(_request: web.Request) -> web.Response:
            nonlocal flaky_hits
            flaky_hits += 1
            if flaky_hits < 3:
                return web.Response(status=503, text="temporary unavailable")
            return web.json_response({"choices": [{"message": {"content": "OK"}}]})

        async def _auth_fail_handler(_request: web.Request) -> web.Response:
            nonlocal auth_hits
            auth_hits += 1
            return web.Response(status=401, text="invalid api key")

        async def _rate_limit_handler(_request: web.Request) -> web.Response:
            nonlocal rl_hits
            rl_hits += 1
            return web.Response(status=429, text="rate limited")

        app = web.Application()
        app.router.add_post("/flaky", _flaky_handler)
        app.router.add_post("/auth_fail", _auth_fail_handler)
        app.router.add_post("/rate_limit", _rate_limit_handler)

        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)

        base_url = f"http://{server.host}:{server.port}"
        ext = ExternalAgentHub()
        # Override endpoint on test specs locally (never touches real external paid services)
        from dataclasses import replace

        ext.specs["groq_free"] = replace(ext.specs["groq_free"], endpoint=f"{base_url}/flaky")
        ext.specs["sambanova_free"] = replace(ext.specs["sambanova_free"], endpoint=f"{base_url}/auth_fail")
        ext.specs["huggingface_free"] = replace(ext.specs["huggingface_free"], endpoint=f"{base_url}/rate_limit")

        env = {
            "V7_LOCAL_ONLY": "0",
            "AI_FREE_PROVIDERS": "groq,sambanova,huggingface",
            "GROQ_API_KEY": "test-free-key",
            "GROQ_FREE_HARD_STOP": "1",
            "SAMBANOVA_API_KEY": "bad-key",
            "SAMBANOVA_FREE_HARD_STOP": "1",
            "HF_API_KEY": "rl-key",
            "HF_FREE_HARD_STOP": "1",
            "OPENROUTER_API_KEY": "test-or-key",
        }
        with patch.dict(os.environ, env, clear=False):
            # 1) Transient 503 succeeds on 3rd attempt (2 safe retries) -> connected_verified
            r_ok = await ext.probe_agent("groq_free", allow_external_http=True, max_retries=2, timeout_s=3.0)
            self.assertTrue(r_ok.connected)
            self.assertEqual(r_ok.status, "connected_verified")
            self.assertEqual(r_ok.attempts, 3)
            self.assertEqual(r_ok.retries_used, 2)
            self.assertEqual(r_ok.response_preview, "OK")
            self.assertEqual(flaky_hits, 3)

            # 2) HTTP 401 MUST NOT retry (safe bounded policy)
            r_401 = await ext.probe_agent("sambanova_free", allow_external_http=True, max_retries=2, timeout_s=3.0)
            self.assertFalse(r_401.connected)
            self.assertEqual(r_401.status, "probe_failed")
            self.assertEqual(r_401.attempts, 1)
            self.assertEqual(r_401.retries_used, 0)
            self.assertEqual(auth_hits, 1)

            # 3) HTTP 429 MUST NOT retry
            r_429 = await ext.probe_agent("huggingface_free", allow_external_http=True, max_retries=2, timeout_s=3.0)
            self.assertFalse(r_429.connected)
            self.assertEqual(r_429.attempts, 1)
            self.assertEqual(rl_hits, 1)

            # 4) Non-:free OpenRouter model is strictly blocked
            ext.specs["openrouter_free"] = replace(
                ext.specs["openrouter_free"],
                default_free_model="openai/gpt-4o",
            )
            r_paid_or = await ext.probe_agent("openrouter_free", allow_external_http=True, max_retries=2)
            self.assertFalse(r_paid_or.connected)
            self.assertEqual(r_paid_or.status, "unconfigured")
            self.assertEqual(r_paid_or.reason, "non_free_model_blocked")

    async def test_separated_report_and_zero_token_catalog_mode(self) -> None:
        # Internal 20 agents are preserved intact
        self.assertEqual(len(self.hub.list_agents()), 20)

        # Separated report keeps internal 20 and external verified count strictly separate
        rep = self.hub.separated_agent_report()
        self.assertTrue(rep["zero_paid_spend_enforced"])
        self.assertTrue(rep["zero_token_catalog_mode"])
        self.assertEqual(rep["internal_agents"]["count"], 20)
        self.assertEqual(rep["internal_agents"]["ai_tokens_per_catalog_query"], 0)
        self.assertGreaterEqual(rep["external_agents"]["adapters_registered"], 20)
        self.assertEqual(rep["external_agents"]["connected_verified_count"], 0)
        self.assertEqual(rep["external_agents"]["blocked_paid_count"], 4)

        # Ordinary product search consumes 0 AI tokens
        tokens_before = self.guard.status_summary().get("since_start_tokens", 0)
        res = self.store.handle_query("TP-Link AX55", include_admin=False)
        tokens_after = self.guard.status_summary().get("since_start_tokens", 0)
        self.assertTrue(res.get("should_reply"))
        self.assertIn("so'm", res.get("reply", "").lower())
        self.assertEqual(tokens_before, tokens_after)


class TestExternalAgentsHTTPRoutes(AioHTTPTestCase):
    async def get_client(self, server):
        self.enterContext(patch.object(bot, "BOT_API_KEY", "v71-api-secret"))
        client = await super().get_client(server)
        return client

    async def get_application(self):
        return bot.build_web_app(client=None)

    async def test_external_agents_endpoints_separation_and_admin_guard(self) -> None:
        r_list = await self.client.get("/api/v1/agents")
        self.assertEqual(r_list.status, 200)
        d_list = await r_list.json()
        self.assertEqual(d_list["total_agents"], 20)
        self.assertEqual(d_list["internal_agents_count"], 20)
        self.assertGreaterEqual(d_list["external_agents_registered"], 20)

        r_ext = await self.client.get("/api/v1/agents/external")
        self.assertEqual(r_ext.status, 200)
        d_ext = await r_ext.json()
        self.assertTrue(d_ext["ok"])
        self.assertEqual(d_ext["internal_agents"]["count"], 20)
        self.assertEqual(d_ext["external_agents"]["blocked_paid_count"], 4)

        # Unauthenticated probe is rejected
        r_unauth = await self.client.post("/api/v1/agents/external/probe", json={})
        self.assertEqual(r_unauth.status, 401)

        # Authorized probe succeeds safely in local-only mode without paid spend
        r_probe = await self.client.post(
            "/api/v1/agents/external/probe",
            headers={"X-API-Key": "v71-api-secret"},
            json={"allow_external_http": False, "max_retries": 1},
        )
        self.assertEqual(r_probe.status, 200)
        d_probe = await r_probe.json()
        self.assertTrue(d_probe["ok"])
        self.assertTrue(d_probe["zero_paid_spend_enforced"])
        self.assertEqual(d_probe["internal_agents"]["count"], 20)


if __name__ == "__main__":
    unittest.main()
