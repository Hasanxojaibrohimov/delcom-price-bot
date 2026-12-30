import os
import unittest
from unittest.mock import patch, AsyncMock, MagicMock
from ai_router import SmartModelRouter

GROQ = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
BASE = "http://portkey.railway.internal:8787/v1"
ENV = {"V7_USE_PORTKEY": "1", "PORTKEY_BASE_URL": BASE}

class PortkeyTests(unittest.IsolatedAsyncioTestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(SmartModelRouter()._portkey_route(GROQ, "openai/gpt-oss-20b"))

    def test_free_routes(self):
        with patch.dict(os.environ, ENV, clear=True):
            router = SmartModelRouter()
            self.assertEqual(router._portkey_route(GROQ, "openai/gpt-oss-120b"), (BASE + "/chat/completions", {"x-portkey-provider": "groq"}))
            self.assertEqual(router._portkey_route(OPENROUTER, "openrouter/free"), (BASE + "/chat/completions", {"x-portkey-provider": "openrouter"}))

    def test_paid_and_arbitrary_provider_blocked(self):
        with patch.dict(os.environ, ENV, clear=True):
            router = SmartModelRouter()
            self.assertIsNone(router._portkey_route(OPENROUTER, "openai/gpt-4o"))
            self.assertIsNone(router._portkey_route("https://example.com/chat/completions", "openrouter/free"))

    def test_untrusted_gateway_blocked(self):
        with patch.dict(os.environ, {"V7_USE_PORTKEY": "1", "PORTKEY_BASE_URL": "https://example.com/v1"}, clear=True):
            self.assertIsNone(SmartModelRouter()._portkey_route(GROQ, "openai/gpt-oss-20b"))

    async def test_transport_headers(self):
        response = MagicMock(status=200)
        response.json = AsyncMock(return_value={"choices":[{"message":{"content":'{"i":"other"}'}}],"usage":{"prompt_tokens":4,"completion_tokens":3}})
        request_cm = MagicMock()
        request_cm.__aenter__ = AsyncMock(return_value=response)
        request_cm.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.post.return_value = request_cm
        session_cm = MagicMock()
        session_cm.__aenter__ = AsyncMock(return_value=session)
        session_cm.__aexit__ = AsyncMock(return_value=False)
        with patch.dict(os.environ, ENV, clear=True), patch("aiohttp.ClientSession", return_value=session_cm):
            await SmartModelRouter()._call_openai_compat(url=GROQ, api_key="test-key",model="openai/gpt-oss-20b",system_prompt="JSON only",user_text="test",max_tokens=40,provider_name="groq_L1",level=1)
        args, kwargs = session.post.call_args
        self.assertEqual(args[0], BASE+"/chat/completions")
        self.assertEqual(kwargs["headers"]["x-portkey-provider"], "groq")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertFalse(kwargs["allow_redirects"])
