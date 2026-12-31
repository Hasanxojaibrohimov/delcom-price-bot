"""Automated tests for Userbot state persistence, Apps Script API client, markup & auth."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bot
from catalog import CatalogStore, Product

USERBOT_PATH = Path(__file__).resolve().parent.parent / "userbot" / "main.py"


def _load_userbot_module():
    spec = importlib.util.spec_from_file_location("delcom_userbot_main", str(USERBOT_PATH))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeHTTPResponse:
    def __init__(self, status: int, text: str) -> None:
        self.status = status
        self._text = text

    async def text(self) -> str:
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.closed = False

    def post(self, url, json=None, allow_redirects=True):
        self.calls.append({"url": url, "json": json, "allow_redirects": allow_redirects})
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


class TestUserbotStateAndClient(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.userbot = _load_userbot_module()

    def test_userbot_state_store_atomic_persistence_and_reload(self) -> None:
        state_file = os.path.join(self.tmpdir.name, "userbot_state.json")
        st = self.userbot.UserbotStateStore(path=state_file, owner_silence_seconds=600)
        st.set_auto_reply(False)
        st.disable_chat(1001)
        st.disable_chat(2002)
        st.record_owner_reply(3003, now=time.time())

        # Reload from disk into a fresh instance
        reloaded = self.userbot.UserbotStateStore(path=state_file, owner_silence_seconds=600)
        self.assertFalse(reloaded.auto_reply_enabled)
        self.assertTrue(reloaded.is_chat_disabled(1001))
        self.assertTrue(reloaded.is_chat_disabled(2002))
        self.assertTrue(reloaded.is_owner_silenced(3003))

        # Enabling a chat clears both disabled flag and silence timer
        reloaded.enable_chat(1001)
        reloaded2 = self.userbot.UserbotStateStore(path=state_file, owner_silence_seconds=600)
        self.assertFalse(reloaded2.is_chat_disabled(1001))
        self.assertTrue(reloaded2.is_chat_disabled(2002))

    def test_userbot_echo_tracking_prevents_false_owner_lockout(self) -> None:
        state_file = os.path.join(self.tmpdir.name, "state_echo.json")
        st = self.userbot.UserbotStateStore(path=state_file, owner_silence_seconds=600)
        t0 = 1_700_000_000.0
        st.remember_bot_message(chat_id=555, msg_id=98765, now=t0)

        # Even if Telegram event arrives 10s later, exact msg_id still identifies own reply
        self.assertTrue(st.is_own_bot_message(msg_id=98765, chat_id=555, now=t0 + 10.0))
        # Different msg_id after 10s is recognized as a genuine owner reply
        self.assertFalse(st.is_own_bot_message(msg_id=98766, chat_id=555, now=t0 + 10.0))

    def test_userbot_state_prunes_expired_entries(self) -> None:
        state_file = os.path.join(self.tmpdir.name, "state_prune.json")
        st = self.userbot.UserbotStateStore(path=state_file, owner_silence_seconds=120)
        st.last_owner_reply[11] = 1000.0
        st.last_owner_reply[22] = 5000.0
        st.prune_expired(now=5050.0)
        self.assertNotIn(11, st.last_owner_reply)
        self.assertIn(22, st.last_owner_reply)

    async def test_call_apps_script_retries_on_503_and_injects_api_key(self) -> None:
        fake_session = _FakeSession(
            [
                _FakeHTTPResponse(503, "Service Unavailable"),
                _FakeHTTPResponse(200, json.dumps({"ok": True, "should_reply": True, "reply": "$121"})),
            ]
        )
        res = await self.userbot.call_apps_script(
            {"action": "search", "text": "i5 12400f"},
            session=fake_session,
            url="https://script.google.com/macros/s/test/exec",
            api_key="secret-123",
            max_retries=2,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["should_reply"])
        self.assertEqual(len(fake_session.calls), 2)
        self.assertEqual(fake_session.calls[0]["json"]["api_key"], "secret-123")

    async def test_call_apps_script_handles_invalid_json_gracefully(self) -> None:
        fake_session = _FakeSession([_FakeHTTPResponse(200, "<html>Login required</html>")])
        res = await self.userbot.call_apps_script(
            {"action": "search", "text": "RTX 5060"},
            session=fake_session,
            url="https://script.google.com/macros/s/test/exec",
            api_key="secret-123",
            max_retries=1,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "invalid_json")


class TestCatalogMarkupStateAndApiAuth(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

    def test_catalog_atomic_state_persistence_and_markup(self) -> None:
        state_path = os.path.join(self.tmpdir.name, "state.json")
        store = CatalogStore(state_path=state_path)
        store.markup_mode = "percent"
        store.markup_percent = 12.0
        store.usd_rate = 12500.0
        store.disable_chat(424242)

        # Ensure no leftover .tmp files exist after atomic replace
        leftovers = [f for f in os.listdir(self.tmpdir.name) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [])

        reloaded = CatalogStore(state_path=state_path)
        self.assertEqual(reloaded.markup_percent, 12.0)
        self.assertEqual(reloaded.usd_rate, 12500.0)
        self.assertTrue(reloaded.is_chat_disabled(424242))

        # Populate sample product and verify search + markup + zero supplier leaks
        reloaded.set_source_products(
            "delcom",
            [
                Product(
                    "INT-12400F",
                    "Intel Core i5-12400F LGA1700",
                    "Intel",
                    "i5-12400F",
                    "6C/12T",
                    100.0,
                    "USD",
                    "Bor",
                    "Delcom",
                    "Opt",
                    "2026-12-30",
                    "",
                )
            ],
            "now",
        )
        res = reloaded.handle_query("i5 12400f narxi qancha")
        self.assertTrue(res["should_reply"])
        self.assertNotIn("delcom", res["reply"].lower())
        # 100 USD * 1.12 = 112 USD * 12500 = 1,400,000 so'm
        self.assertIn("1 400 000", res["reply"])

    def test_bot_check_api_auth_constant_time(self) -> None:
        with patch.object(bot, "BOT_API_KEY", "super-secret-key"):
            req_bearer = SimpleNamespace(headers={"Authorization": "Bearer super-secret-key"})
            req_header = SimpleNamespace(headers={"X-API-Key": "super-secret-key"})
            req_bad = SimpleNamespace(headers={"Authorization": "Bearer wrong"})
            self.assertTrue(bot.check_api_auth(req_bearer))
            self.assertTrue(bot.check_api_auth(req_header))
            self.assertFalse(bot.check_api_auth(req_bad))


if __name__ == "__main__":
    unittest.main()
