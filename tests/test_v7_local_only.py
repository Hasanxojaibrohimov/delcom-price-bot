"""External inference must stay off even with working credentials."""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

from ai_router import SmartModelRouter
from v6.ai_switch import local_only
from v6.db import V6Database
from v6.smart_document import analyze_product_image_groq, extract_text_local
from v6.smart_voice import SmartVoiceEngine


class LocalSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "GROQ_API_KEY": "fixture", "OPENROUTER_API_KEY": "fixture",
            "GEMINI_API_KEY": "fixture", "GEMINI_FREE_MODEL": "gemini-test",
            "AI_FREE_PROVIDERS": "groq,gemini", "GROQ_FREE_HARD_STOP": "1",
            "GEMINI_FREE_HARD_STOP": "1", "V7_TEAM_MODE": "1",
            "V7_USE_LITELLM": "1", "V7_USE_PORTKEY": "1",
            "V7_DISCOVER_FREE_MODELS": "1", "V7_GROQ_MEDIA": "1", "V7_LOCAL_ONLY": "1",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.router = SmartModelRouter()
        self.switch = self.router.ai_switch

    def test_railway_defaults_to_local(self):
        del os.environ["V7_LOCAL_ONLY"]
        os.environ["RAILWAY_ENVIRONMENT"] = "production"
        self.assertTrue(local_only())
        os.environ["V7_LOCAL_ONLY"] = "invalid"
        self.assertTrue(local_only())

    def test_registry_cannot_enable_remote_calls(self):
        self.assertFalse(self.router.has_ai_provider())
        self.assertEqual(self.switch.order([("groq", "url", "fixture", "model")]), [])
        status = self.router.switch_status()
        self.assertFalse(status["team_ready"])
        self.assertFalse(status["team_mode"])
        self.assertTrue(status["checks"]["local_only"])
        self.assertNotIn("fixture", str(status))
        self.assertNotIn("configured_unverified", str(status))

    def test_token_audit_uzt_midnight(self):
        with tempfile.TemporaryDirectory() as tmp, patch("v6.db.tashkent_today", return_value="2026-01-02"):
            db = V6Database(os.path.join(tmp, "test.sqlite"))
            boot = datetime(2026, 1, 1, 18, 30, tzinfo=timezone.utc)
            self.assertEqual(self.switch.usage(db, boot)["today_tokens"], 0)
            with db.conn() as conn:
                conn.executemany("""INSERT INTO ai_usage_log
                    (day, month, session_id, input_tokens, output_tokens, created_at)
                    VALUES (?, '2026-01', 'test', ?, ?, ?)""", [
                    ("2026-01-01", 5, 7, "2026-01-01T18:00:00Z"),
                    ("2026-01-01", 1, 2, "2026-01-01T18:40:00Z"),
                    ("2026-01-02", 3, 2, "2026-01-01T19:10:00Z"),
                    ("2026-01-02", 0, 0, "2026-01-01T19:20:00Z"),
                ])
            self.assertEqual(self.switch.usage(db, boot), {
                "today_tokens": 5, "since_start_tokens": 8, "last_token_utc": "2026-01-01T19:10:00Z"
            })

    async def test_no_ai_requests_even_for_forced_routes(self):
        self.router._call_openai_compat = AsyncMock()
        self.router._call_gemini = AsyncMock()
        self.router._call_free_litellm = AsyncMock()
        self.router._refresh_free_models = AsyncMock()
        for level in (1, 2):
            result = await self.router.route_async("TP-Link TL-WR840N", force_ai_level=level)
            self.assertEqual((result.level, result.input_tokens, result.output_tokens), (0, 0, 0))
            self.assertIsNone(await self.router._call_tier_llm(level=level, text="PC", usd_rate=12000))
        for fn in (self.router._call_openai_compat, self.router._call_gemini,
                   self.router._call_free_litellm, self.router._refresh_free_models):
            fn.assert_not_awaited()
        self.assertEqual(self.switch.diagnostics()["last_result"]["local_nlu"], "ok")

    async def test_transport_guard(self):
        args = dict(model="test", system_prompt="test", user_text="test", max_tokens=5,
                    provider_name="test", level=1)
        with patch("aiohttp.ClientSession") as session:
            await self.router._refresh_free_models()
            self.assertIsNone(await self.router._call_openai_compat(url="https://example.com",
                                                                  api_key="fixture", **args))
            self.assertIsNone(await self.router._call_gemini(**args))
            session.assert_not_called()

    async def test_voice_uses_only_local_backend(self):
        with patch.object(SmartVoiceEngine, "_check_faster_whisper", return_value=True):
            voice = SmartVoiceEngine(groq_api_key="fixture", ai_switch=self.switch)
        voice._transcribe_groq_whisper = AsyncMock()
        voice._transcribe_local_sync = Mock(return_value="TP-Link 840")
        result = await voice.transcribe_bytes(b"fixture")
        self.assertTrue(result["ok"])
        voice._transcribe_groq_whisper.assert_not_awaited()
        voice._transcribe_local_sync.assert_called_once()
        self.assertEqual(self.switch.diagnostics()["last_result"]["local_whisper"], "ok")

    def test_vision_and_local_document(self):
        remote = Mock()
        self.assertIsNone(self.switch.vision(remote, b"image"))
        remote.assert_not_called()
        with patch("urllib.request.urlopen") as http:
            self.assertIsNone(analyze_product_image_groq(b"image"))
            http.assert_not_called()
        doc = self.switch.run_local("local_document", extract_text_local, "list.txt", b"GPU RTX 5060")
        self.assertIn("RTX 5060", doc["text"])
        self.assertNotIn("RTX 5060", str(self.switch.diagnostics()))
