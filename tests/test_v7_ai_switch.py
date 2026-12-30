import os
import unittest
from unittest.mock import patch, AsyncMock
from ai_router import SmartModelRouter, RoutedIntent
from v6.ai_switch import AISwitch

ENV = {"GROQ_API_KEY":"fake", "AI_FREE_PROVIDERS":"groq",
       "GROQ_FREE_HARD_STOP":"1", "OPENROUTER_API_KEY":"fake",
       "V7_TEAM_MODE":"1"}

class SwitchTests(unittest.IsolatedAsyncioTestCase):
    def test_registry_no_keys(self):
        with patch.dict(os.environ, ENV, clear=True):
            s=SmartModelRouter().switch_status()
            self.assertEqual(len(s["provider_registry"]),20)
            self.assertEqual(s["provider_registry"]["groq"]["state"],"configured_unverified")
            self.assertEqual(s["provider_registry"]["anthropic"]["state"],"inactive")
            self.assertNotIn("fake",str(s))

    def test_credential_not_equal_permission(self):
        with patch.dict(os.environ, {"GROQ_API_KEY":"secret","OPENAI_API_KEY":"secret"}, clear=True):
            s=SmartModelRouter().switch_status()["provider_registry"]
            self.assertEqual(s["groq"]["state"],"credential_present_inactive")
            self.assertEqual(s["openai"]["state"],"credential_present_inactive")

    def test_diverse_routes_and_cap(self):
        r=[("a","u","k","m1"),("a","u","k","m2"),("b","u","k","m1"),("c","u","k","m1")]
        self.assertEqual([x[0] for x in AISwitch({}).order(r)],["a","b","c"])

    async def test_two_providers_agree(self):
        with patch.dict(os.environ, ENV, clear=True):
            r=SmartModelRouter()
            r._call_openai_compat=AsyncMock(side_effect=[
                RoutedIntent(intent="budget_build",budget_usd=900,level=2,provider_used="groq",input_tokens=20,output_tokens=10),
                RoutedIntent(intent="budget_build",budget_usd=900,level=2,provider_used="openrouter",input_tokens=30,output_tokens=11)])
            result=await r._call_tier_llm(level=2,text="PC",usd_rate=12000)
            self.assertEqual(result.fallback_reason,"two_agent_agreement")
            self.assertEqual(result.input_tokens,50)
            self.assertEqual(result.output_tokens,21)
            self.assertEqual(r._call_openai_compat.await_count,2)

    async def test_disagreement_safe(self):
        with patch.dict(os.environ, ENV, clear=True):
            r=SmartModelRouter()
            r._call_openai_compat=AsyncMock(side_effect=[
                RoutedIntent(intent="budget_build",budget_usd=900,level=2,provider_used="groq"),
                RoutedIntent(intent="budget_build",budget_usd=2000,level=2,provider_used="openrouter")])
            result=await r._call_tier_llm(level=2,text="PC",usd_rate=12000)
            self.assertEqual(result.intent,"other")
            self.assertIsNone(result.budget_usd)
            self.assertEqual(result.fallback_reason,"agent_disagreement_local_review")

    async def test_simple_request_does_not_call_all_agents(self):
        with patch.dict(os.environ, ENV, clear=True):
            r=SmartModelRouter()
            r._call_openai_compat=AsyncMock(return_value=RoutedIntent(intent="other",level=1))
            await r._call_tier_llm(level=1,text="PC",usd_rate=12000)
            self.assertEqual(r._call_openai_compat.await_count,1)

    async def test_missing_second_agent_not_reported_as_consensus(self):
        with patch.dict(os.environ, ENV, clear=True):
            r=SmartModelRouter()
            r._call_openai_compat=AsyncMock(side_effect=[RoutedIntent(intent="other",level=2),None])
            result=await r._call_tier_llm(level=2,text="PC",usd_rate=12000)
            self.assertEqual(result.fallback_reason,"single_agent_only_unconfirmed")

if __name__ == "__main__":
    unittest.main()
