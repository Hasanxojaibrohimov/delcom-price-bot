"""
Smart Voice / Groq Whisper / Telegram Business regression tests.

Covers:
  - Groq whisper-large-v3-turbo is used first; local faster-whisper is the fallback.
  - No backend = clear fallback error; status never leaks the API key.
  - Local fallback always removes its temporary audio file.
  - Telegram Business voice messages are transcribed and routed to Smart Search.
  - Voice/text in disabled personal chats is ignored.
  - delegate_legacy voice/text reaches the Smart PC Builder callback.
  - getUpdates polling asks Telegram for business_message updates.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tg_bot_api
import v6.smart_voice as smart_voice_mod
from tg_bot_api import ALLOWED_UPDATES, TelegramBotAPIRunner
from v6.smart_voice import SmartVoiceEngine


class _FakeVoiceEngine:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def transcribe_bytes(self, audio_bytes, filename="voice.ogg"):
        self.calls.append((audio_bytes, filename))
        return self.result


class _FakeSearchEngine:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def process_message(self, text, session_id="", include_admin=False, is_bot_api=False):
        self.calls.append((text, session_id, include_admin, is_bot_api))
        return self.result


class _FakeStore:
    def __init__(self, auto_reply_enabled=True):
        self.auto_reply_enabled = auto_reply_enabled
        self.usd_rate = 12250.0
        self.markup_percent = 10.0
        self.handle_query_calls = []

    def handle_query(self, text, **kwargs):
        self.handle_query_calls.append((text, kwargs))
        return {"should_reply": True, "reply": "Catalog javobi: 1 000 000 so'm"}


def _zt(**kwargs):
    base = {
        "mode": "action_reply",
        "product": None,
        "candidates": [],
        "album_products": [],
        "caption": "",
        "text_reply": "Natija: 1 000 000 so'm",
        "include_price_in_image": False,
        "admin_reply": "",
        "action_type": "",
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


def _runner(voice_engine, search_engine, store=None, smart_query_cb=None):
    runner = TelegramBotAPIRunner(
        store=store or _FakeStore(),
        storage=SimpleNamespace(),
        cards_db=SimpleNamespace(),
        search_engine=search_engine,
        voice_engine=voice_engine,
        smart_query_cb=smart_query_cb,
    )
    calls = []

    async def fake_api(session, token, method, payload=None, form=None):
        calls.append((method, payload, form))
        return {"ok": True, "result": {"message_id": 1}}

    async def fake_download(session, token, file_id, preferred_name="voice.ogg"):
        calls.append(("download", {"file_id": file_id}, None))
        return b"OggS-fake-audio"

    runner._api_call = fake_api
    runner._download_voice_audio = fake_download
    return runner, calls


class TestSmartVoiceEngine(unittest.TestCase):
    def test_groq_is_primary_and_local_is_not_called(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-test"}, clear=False):
            engine = SmartVoiceEngine()
            self.assertEqual(engine.groq_model, "whisper-large-v3-turbo")
            called = {"local": False}

            async def fake_groq(audio_bytes, filename="voice.ogg"):
                return "RTX 5060 10 dona narxi qancha"

            def fake_local(audio_bytes, suffix=".ogg"):
                called["local"] = True
                return "local should not run"

            engine._transcribe_groq_whisper = fake_groq
            engine._transcribe_local_sync = fake_local
            res = asyncio.run(engine.transcribe_bytes(b"OggS-data", "voice.ogg"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["backend"], "groq_whisper-large-v3-turbo")
            self.assertTrue(res["used_ai"])
            self.assertIn("RTX 5060", res["text"])
            self.assertFalse(called["local"])

    def test_groq_failure_falls_back_to_local_faster_whisper(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-test"}, clear=False):
            engine = SmartVoiceEngine()

            async def fake_groq(audio_bytes, filename="voice.ogg"):
                return None

            def fake_local(audio_bytes, suffix=".ogg"):
                self.assertEqual(suffix, ".mp3")
                return "i5 12400F qancha turadi"

            engine._transcribe_groq_whisper = fake_groq
            engine._transcribe_local_sync = fake_local
            res = asyncio.run(engine.transcribe_bytes(b"ID3-data", "voice.mp3"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["backend"], "local_whisper_tiny")
            self.assertFalse(res["used_ai"])
            self.assertIn("i5 12400F", res["text"])

    def test_local_fallback_respects_ram_guard(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "", "VOICE_MAX_RAM_MB": "550"}, clear=False):
            engine = SmartVoiceEngine()
            engine._has_faster_whisper = True
            with patch.object(smart_voice_mod, "get_process_memory_mb", return_value=900.0):
                self.assertFalse(engine._local_ram_allows())
                self.assertIsNone(engine._transcribe_local_sync(b"OggS-data", ".ogg"))
            with patch.object(smart_voice_mod, "get_process_memory_mb", return_value=300.0):
                self.assertTrue(engine._local_ram_allows())

    def test_local_temp_file_is_removed(self):
        captured = {}

        class FakeSegment:
            text = " RTX 5060 narxi qancha "

        class FakeWhisperModel:
            def __init__(self, model_name, **kwargs):
                captured["model_name"] = model_name
                captured["init_kwargs"] = kwargs

            def transcribe(self, path, **kwargs):
                captured["path"] = path
                captured["existed_during_call"] = os.path.exists(path)
                captured["kwargs"] = kwargs
                return [FakeSegment()], None

        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisperModel
        with patch.dict(sys.modules, {"faster_whisper": fake_module}):
            engine = SmartVoiceEngine()
            engine._has_faster_whisper = True
            engine.local_model_name = "tiny"
            with patch.object(smart_voice_mod, "get_process_memory_mb", return_value=120.0):
                text = engine._transcribe_local_sync(b"OggS-data", ".ogg")
        self.assertEqual(text, "RTX 5060 narxi qancha")
        self.assertTrue(captured["existed_during_call"])
        self.assertFalse(os.path.exists(captured["path"]))
        self.assertTrue(captured["kwargs"]["vad_filter"])
        self.assertFalse(captured["kwargs"]["condition_on_previous_text"])
        self.assertEqual(captured["init_kwargs"]["compute_type"], "int8")

    def test_no_backend_returns_helpful_error_and_status_hides_key(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk-super-secret-key"}, clear=False):
            engine = SmartVoiceEngine()
            status = engine.status()
            self.assertTrue(status["ready"])
            self.assertTrue(status["groq_configured"])
            self.assertIn("whisper-large-v3-turbo", status["backends"][0])
            self.assertNotIn("gsk-super-secret-key", json.dumps(status))

        with patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False):
            engine = SmartVoiceEngine()
            engine._has_faster_whisper = False
            self.assertFalse(engine.status()["ready"])
            res = asyncio.run(engine.transcribe_bytes(b"OggS-data", "voice.ogg"))
            self.assertFalse(res["ok"])
            self.assertEqual(res["backend"], "unavailable")
            self.assertIn("matn shaklida", res["error"])


class TestTelegramBusinessVoice(unittest.TestCase):
    def _business_voice_msg(self):
        return {
            "message_id": 10,
            "business_connection_id": "biz-conn-1",
            "chat": {"id": 555, "type": "private"},
            "from": {"id": 777, "first_name": "Mijoz", "is_bot": False},
            "voice": {"file_id": "VOICE_FILE_1", "mime_type": "audio/ogg", "duration": 4},
        }

    def test_business_voice_transcribed_and_routed_with_business_id(self):
        voice = _FakeVoiceEngine({
            "ok": True,
            "text": "RTX 5060 2 dona narxi qancha",
            "backend": "groq_whisper-large-v3-turbo",
            "used_ai": True,
        })
        search = _FakeSearchEngine(_zt(text_reply="RTX 5060 — 6 000 000 so'm"))
        runner, calls = _runner(voice, search)
        asyncio.run(runner._handle_message(object(), "123:TEST", self._business_voice_msg()))

        self.assertEqual(len(voice.calls), 1)
        self.assertEqual(search.calls[0][0], "RTX 5060 2 dona narxi qancha")
        self.assertEqual(search.calls[0][1], "bot:555")
        self.assertTrue(search.calls[0][3])
        send_calls = [c for c in calls if c[0] == "sendMessage"]
        self.assertEqual(len(send_calls), 1)
        payload = send_calls[0][1]
        self.assertEqual(payload["business_connection_id"], "biz-conn-1")
        self.assertEqual(payload["chat_id"], 555)
        self.assertIn("so'm", payload["text"])
        self.assertNotIn("$", payload["text"])

    def test_disabled_voice_chat_is_not_processed(self):
        voice = _FakeVoiceEngine({"ok": True, "text": "RTX 5060", "backend": "groq"})
        search = _FakeSearchEngine(_zt())
        runner, calls = _runner(voice, search, store=_FakeStore(auto_reply_enabled=False))
        asyncio.run(runner._handle_message(object(), "123:TEST", self._business_voice_msg()))
        self.assertEqual(voice.calls, [])
        self.assertEqual(search.calls, [])
        self.assertEqual(calls, [])

    def test_voice_transcription_error_is_reported_without_search(self):
        voice = _FakeVoiceEngine({
            "ok": False,
            "error": "Ovozli xabarni matnga o'girish moduli hozircha ishlamadi.",
            "text": "",
            "backend": "unavailable",
        })
        search = _FakeSearchEngine(_zt())
        runner, calls = _runner(voice, search)
        asyncio.run(runner._handle_message(object(), "123:TEST", self._business_voice_msg()))
        self.assertEqual(search.calls, [])
        send_calls = [c for c in calls if c[0] == "sendMessage"]
        self.assertEqual(len(send_calls), 1)
        self.assertIn("ishlamadi", send_calls[0][1]["text"])
        self.assertEqual(send_calls[0][1]["business_connection_id"], "biz-conn-1")

    def test_voice_delegate_reaches_smart_pc_builder_callback(self):
        voice = _FakeVoiceEngine({
            "ok": True,
            "text": "800 dollar ga kompyuter yig'ib ber",
            "backend": "groq_whisper-large-v3-turbo",
            "used_ai": True,
        })
        search = _FakeSearchEngine(_zt(mode="delegate_legacy", text_reply=""))
        smart_calls = []

        async def fake_smart(text, **kwargs):
            smart_calls.append((text, kwargs))
            return {"should_reply": True, "reply": "PC build: 9 800 000 so'm", "is_budget_build": True}

        runner, calls = _runner(voice, search, smart_query_cb=fake_smart)
        asyncio.run(runner._handle_message(object(), "123:TEST", self._business_voice_msg()))

        self.assertEqual(len(smart_calls), 1)
        self.assertEqual(smart_calls[0][0], "800 dollar ga kompyuter yig'ib ber")
        self.assertEqual(smart_calls[0][1]["session_id"], "bot:555")
        self.assertTrue(smart_calls[0][1]["reply_on_no_match"])
        send_calls = [c for c in calls if c[0] == "sendMessage"]
        self.assertEqual(len(send_calls), 1)
        self.assertIn("9 800 000 so'm", send_calls[0][1]["text"])

    def test_runner_reuses_live_bot_voice_engine_and_smart_query(self):
        import bot as bot_mod

        runner = TelegramBotAPIRunner(
            store=_FakeStore(),
            storage=SimpleNamespace(),
            cards_db=SimpleNamespace(),
            search_engine=_FakeSearchEngine(_zt()),
        )
        self.assertIs(runner.voice_engine, bot_mod.v6_engine.voice)
        self.assertIs(runner.smart_query_cb, bot_mod.process_smart_query)

    def test_polling_requests_business_message_updates(self):
        self.assertIn("business_message", ALLOWED_UPDATES)
        runner, calls = _runner(_FakeVoiceEngine({"ok": False}), _FakeSearchEngine(_zt()))
        started = asyncio.Event()

        async def fake_api(session, token, method, payload=None, form=None):
            calls.append((method, payload, form))
            if method == "getUpdates":
                started.set()
                await asyncio.sleep(10)
            return {"ok": True, "result": []}

        runner._api_call = fake_api
        runner.active = True

        class FakeSession:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        async def run_once():
            with patch.dict(os.environ, {"TG_BOT_TOKEN": "123:TEST"}, clear=False), \
                 patch.object(tg_bot_api.aiohttp, "ClientSession", FakeSession):
                task = asyncio.create_task(runner._poll_loop())
                await asyncio.wait_for(started.wait(), timeout=1.0)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        asyncio.run(run_once())
        get_updates = [c for c in calls if c[0] == "getUpdates"]
        self.assertEqual(len(get_updates), 1)
        self.assertIn("business_message", get_updates[0][1]["allowed_updates"])


if __name__ == "__main__":
    unittest.main()
