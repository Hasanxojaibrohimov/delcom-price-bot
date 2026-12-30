"""V7 router unit tests; network calls are mocked."""
import os
import unittest
from unittest.mock import patch, AsyncMock
from ai_router import SmartModelRouter, RoutedIntent, V7_PROVIDER_CATALOG

class V7RouterTests(unittest.IsolatedAsyncioTestCase):
    def test_catalog_20(self):
        self.assertEqual(len(V7_PROVIDER_CATALOG), 20)

    def test_unverified_and_paid_disabled(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY":"fake","GROQ_API_KEY":"fake","AI_FREE_PROVIDERS":"groq,openai"}, clear=True):
            self.assertFalse(SmartModelRouter().has_ai_provider())

    def test_groq_free_confirmed(self):
        with patch.dict(os.environ, {"GROQ_API_KEY":"fake","AI_FREE_PROVIDERS":"groq","GROQ_FREE_HARD_STOP":"1"}, clear=True):
            r=SmartModelRouter()
            self.assertEqual(r._provider_chain(1)[0][3],"openai/gpt-oss-20b")
            self.assertEqual(r._provider_chain(2)[0][3],"openai/gpt-oss-120b")

    def test_openrouter_free_only(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY":"fake"}, clear=True):
            self.assertEqual(SmartModelRouter()._provider_chain(1)[0][3],"openrouter/free")

    def test_additional_provider_explicit_hard_stop(self):
        with patch.dict(os.environ, {"AI_FREE_PROVIDERS":"sambanova","SAMBANOVA_API_KEY":"fake","SAMBANOVA_FREE_MODEL":"test"}, clear=True):
            r=SmartModelRouter()
            self.assertFalse(r.has_ai_provider())
            os.environ["SAMBANOVA_FREE_HARD_STOP"]="1"
            self.assertEqual(r._provider_chain(1)[0][0],"sambanova")

    def test_expired_trial(self):
        with patch.dict(os.environ, {"AI_FREE_PROVIDERS":"cerebras","CEREBRAS_API_KEY":"fake","CEREBRAS_FREE_HARD_STOP":"1","CEREBRAS_TRIAL_MODEL":"test","CEREBRAS_TRIAL_EXPIRES":"2000-01-01"}, clear=True):
            self.assertFalse(SmartModelRouter().has_ai_provider())

    async def test_failover_and_cooldown(self):
        env={"GROQ_API_KEY":"fake","AI_FREE_PROVIDERS":"groq","GROQ_FREE_HARD_STOP":"1","OPENROUTER_API_KEY":"fake"}
        with patch.dict(os.environ, env, clear=True):
            r=SmartModelRouter()
            ok=RoutedIntent(intent="other")
            r._call_openai_compat=AsyncMock(side_effect=[None,ok,ok])
            self.assertIs(await r._call_tier_llm(level=1,text="PC",usd_rate=12000),ok)
            self.assertEqual(r._call_openai_compat.await_count,2)
            self.assertIs(await r._call_tier_llm(level=1,text="PC",usd_rate=12000),ok)
            self.assertEqual(r._call_openai_compat.await_count,3)

    async def test_contact_details_not_sent(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY":"fake"}, clear=True):
            r=SmartModelRouter()
            r._call_openai_compat=AsyncMock()
            self.assertIsNone(await r._call_tier_llm(level=1,text="Email: demo@example.com",usd_rate=12000))
            r._call_openai_compat.assert_not_awaited()

    async def test_no_ai_local_fallback(self):
        with patch.dict(os.environ, {}, clear=True):
            r=SmartModelRouter()
            self.assertEqual((await r.route_async("TP-Link AX73")).level,0)

if __name__ == "__main__":
    unittest.main()
