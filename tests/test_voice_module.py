"""
Comprehensive test suite for AIDelcom Smart Voice Module:
  1. Groq Whisper API primary (free tier whisper-large-v3-turbo, auto UZ/RU/EN detection, OGG/OPUS)
  2. Automatic fallback to local faster-whisper on HTTP 429 rate-limit / error / missing key
  3. Server RAM/cgroup resource guard for local faster-whisper
  4. Real Telegram OGG/OPUS PyAV decoding & guaranteed temporary file cleanup
  5. Spoken hardware transcript normalization & dot-command neutralization
  6. All 4 practical voice queries end-to-end across Delcom, Age, FortPro, R23 (UZS-only, real photo)
  7. Telegram Business voice messages & disabled personal chats guard (zero STT calls when disabled)
  8. No hardcoded GROQ_API_KEY in source code
"""

from __future__ import annotations

import asyncio
import glob
import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image

from bot import _extract_telethon_voice_filename
from catalog import CatalogStore, Product, extract_quantity
from miniapp_db import MiniAppStorage
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from v6.engine import AIDelcomV6Engine
from v6.smart_voice import (
    SmartVoiceEngine,
    decode_audio_file_to_16k_f32,
    normalize_voice_transcript,
)
from zero_token_search import ZeroTokenSearchEngine


def _make_real_ogg_opus_bytes(duration_s: float = 0.6) -> bytes:
    """Create a real Telegram-compatible 48 kHz mono OGG/OPUS byte stream using PyAV."""
    import av  # type: ignore
    import numpy as np  # type: ignore

    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tf:
        path = tf.name
    try:
        container = av.open(path, mode="w", format="ogg")
        stream = container.add_stream("libopus", rate=48000)
        n_samples = int(48000 * duration_s)
        samples = (np.sin(2 * np.pi * 440 * np.arange(n_samples) / 48000) * 1200).astype(np.int16)
        for i in range(0, len(samples), 960):
            chunk = samples[i : i + 960]
            if len(chunk) < 960:
                chunk = np.pad(chunk, (0, 960 - len(chunk)))
            frame = av.AudioFrame.from_ndarray(chunk.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = 48000
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)
        container.close()
        with open(path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(path):
            os.unlink(path)


class _FakeResponse:
    def __init__(self, status: int, json_data=None, text_data: str = "", headers=None):
        self.status = status
        self._json = json_data or {}
        self._text = text_data
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self):
        return self._json

    async def text(self):
        return self._text


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def post(self, url, headers=None, data=None):
        self.calls.append({"url": url, "headers": headers or {}, "data": data})
        return self._responses.pop(0)


def _build_four_supplier_catalog(tmpdir: str):
    """Build a realistic catalog spanning Delcom, Age, FortPro, and R23 + verified real card photos."""
    store = CatalogStore(state_path=os.path.join(tmpdir, "state.json"))
    store.usd_rate = 12250.0
    store.markup_percent = 10.0
    store.currency_display = "UZS"
    store.auto_reply_enabled = True

    today = "2026-12-26"
    delcom_items = [
        Product("DL-CPU-14400F", "Intel Core i5-14400F 2.5GHz 20MB LGA1700 OEM", "Intel", "i5-14400F", "LGA1700 10C/16T", 110.0, "USD", "12", "Delcom", "retail", today, ""),
        Product("DL-GPU-5060", "Gigabyte GeForce RTX 5060 EAGLE OC 8GB GDDR7", "Gigabyte", "RTX 5060", "8GB GDDR7", 450.0, "USD", "5", "Delcom", "retail", today, ""),
        Product("DL-PSU-600", "DeepCool PF600 600W 80+ PSU", "DeepCool", "PF600", "600W 80+", 38.0, "USD", "10", "Delcom", "retail", today, ""),
        Product("DL-CASE-1", "DeepCool CC560 Mid-Tower Gaming Case", "DeepCool", "CC560", "ATX 4xFAN", 45.0, "USD", "8", "Delcom", "retail", today, ""),
    ]
    age_items = [
        Product("AG-AX73", "TP-Link Archer AX73 AX5400 Dual-Band Gigabit Wi-Fi 6 Router", "TP-Link", "Archer AX73", "Wi-Fi 6 5400Mbps 6 Antennas", 105.0, "USD", "20", "Age Computers", "wholesale", today, ""),
        Product("AG-AX55", "TP-Link Archer AX55 PRO AX3000 Wi-Fi 6 Router", "TP-Link", "Archer AX55 PRO", "Wi-Fi 6 3000Mbps", 62.0, "USD", "15", "Age Computers", "wholesale", today, ""),
        Product("AG-ANT", "TP-Link TL-ANT2403N 3DBi Antenna", "TP-Link", "TL-ANT2403N", "3DBi", 2.5, "USD", "50", "Age Computers", "wholesale", today, ""),
        Product("AG-MB-H610", "MB Gigabyte H610M K DDR4 LGA1700", "Gigabyte", "H610M K", "LGA1700 DDR4 M.2", 58.0, "USD", "14", "Age Computers", "wholesale", today, ""),
        Product("AG-RAM-16", "Kingston Fury Beast DDR4 16GB 3200MHz", "Kingston", "DDR4 16GB", "DDR4 3200MHz", 36.0, "USD", "25", "Age Computers", "wholesale", today, ""),
    ]
    fortpro_items = [
        Product("FP-EPSON-15160", "Epson L15160 (A3+, струйн.МФУ, LCD, 32стр/мин, 4800x2400dpi, 4красок, USB2.0, WiFi, сетевой, двуст.печать)", "Epson", "L15160", "A3+ InkTank WiFi Duplex 32ppm", 1100.0, "USD", "3", "FortPro", "wholesale", today, ""),
        Product("FP-SSD-512", "SSD M.2 Kingston NV2 500GB NVMe PCIe 4.0", "Kingston", "NV2 500GB", "NVMe 500GB", 34.0, "USD", "18", "FortPro", "wholesale", today, ""),
    ]
    r23_items = [
        Product("R23-COOL-X4", "PCCooler X4 RGB CPU Tower Cooler LGA1700", "PCCooler", "X4 RGB", "120mm TDP 180W", 12.0, "USD", "30", "R23", "wholesale", today, ""),
        Product("R23-SSD-1TB", "SSD M.2 Lexar NM620 1TB NVMe", "Lexar", "NM620 1TB", "NVMe 1TB", 54.0, "USD", "11", "R23", "wholesale", today, ""),
    ]

    store.set_source_products("delcom", delcom_items, today)
    store.set_source_products("age_xlsx", age_items, today)
    store.set_source_products("fortpro", fortpro_items, today)
    store.set_source_products("r23", r23_items, today)

    cards_dir = os.path.join(tmpdir, "cards")
    os.makedirs(cards_dir, exist_ok=True)
    cards_db = ProductCardsDB(db_path=os.path.join(tmpdir, "cards.db"), cards_dir=cards_dir)
    cards_db.sync_from_catalog(store)

    # Mark i5-14400F, TP-Link Archer AX73, and Epson L15160 as having verified real product card images
    for idx, row in enumerate(cards_db.list_all_for_search(), 1):
        dn = (row.get("display_name") or "").lower()
        if any(k in dn for k in ("14400f", "ax73", "l15160")):
            img_path = os.path.join(cards_dir, f"{row['product_id']}.jpg")
            Image.new("RGB", (64, 64), (240, 240, min(255, 200 + idx))).save(img_path, format="JPEG")
            cards_db.save_verified_card(
                product_id=row["product_id"],
                original_image_url=f"https://example.com/real_{idx}.jpg",
                image_source="official_verified",
                image_sha256=f"img_sha_{row['product_id']}",
                card_path=img_path,
                card_sha256=f"card_sha_{row['product_id']}",
                card_size_bytes=os.path.getsize(img_path),
                verification_score=0.98,
                verified_state="verified",
            )

    zero_search = ZeroTokenSearchEngine(store=store, cards_db=cards_db)
    v6 = AIDelcomV6Engine(store, data_dir=tmpdir)
    storage = MiniAppStorage(db_path=os.path.join(tmpdir, "miniapp.db"))
    return store, cards_db, zero_search, v6, storage


class TestAIDelcomVoiceModule(unittest.TestCase):
    def test_01_voice_normalization_and_security(self) -> None:
        self.assertEqual(
            normalize_voice_transcript("ай 5 14 400 ф qancha turadi?"),
            "i5 14400F qancha turadi?",
        )
        self.assertEqual(
            normalize_voice_transcript("тп линк ах 73 dan besh dona kerak"),
            "TP-Link AX73 dan 5 dona kerak",
        )
        self.assertEqual(
            normalize_voice_transcript("o'n ikki million сўмга гейминг компьютер yig'ib ber"),
            "12 million so'mga gaming kompyuter yig'ib ber",
        )
        self.assertEqual(
            normalize_voice_transcript("эпсон эл 15 160 parametrlarini yubor"),
            "Epson L15160 parametrlarini yubor",
        )
        # Voice can NEVER produce admin dot-commands!
        safe_cmd = normalize_voice_transcript(".bot off")
        self.assertFalse(safe_cmd.startswith("."))

    def test_02_extract_quantity_inline_uz_ru_en(self) -> None:
        qty, rest = extract_quantity("TP-Link AX73 dan 5 dona kerak")
        self.assertEqual(qty, 5)
        self.assertEqual(rest, "TP-Link AX73")

        qty2, rest2 = extract_quantity("i5 14400F 3 ta bormi?")
        self.assertEqual(qty2, 3)
        self.assertIn("14400F", rest2)

        qty3, rest3 = extract_quantity("RTX 5060 2 шт нужно")
        self.assertEqual(qty3, 2)
        self.assertIn("RTX 5060", rest3)

        # Must NOT misparse PC budget or RAM capacity
        qty4, _ = extract_quantity("12 million so'mga gaming kompyuter yig'ib ber")
        self.assertEqual(qty4, 1)

    def test_03_ogg_opus_decode_and_temp_file_cleanup(self) -> None:
        ogg_bytes = _make_real_ogg_opus_bytes(0.5)
        self.assertTrue(ogg_bytes.startswith(b"OggS"))

        with tempfile.NamedTemporaryFile(prefix="aidelcom_voice_test_", suffix=".ogg", delete=False) as tf:
            tf.write(ogg_bytes)
            p = tf.name
        try:
            pcm = decode_audio_file_to_16k_f32(p)
            self.assertGreater(len(pcm), 4000)
        finally:
            os.unlink(p)

        # Ensure SmartVoiceEngine cleans temp files even when local model raises an error
        eng = SmartVoiceEngine(groq_api_key="")
        eng._has_faster_whisper = True
        before_tmp = set(glob.glob(os.path.join(tempfile.gettempdir(), "aidelcom_voice_*")))
        with patch("v6.smart_voice.decode_audio_file_to_16k_f32", side_effect=RuntimeError("simulated decode fail")):
            res = asyncio.run(eng.transcribe_bytes(ogg_bytes, filename="voice.ogg"))
        after_tmp = set(glob.glob(os.path.join(tempfile.gettempdir(), "aidelcom_voice_*")))
        self.assertFalse(res["ok"])
        self.assertEqual(before_tmp, after_tmp)
        self.assertEqual(eng.status()["temp_files_cleaned"], 1)

    def test_04_groq_primary_and_auto_fallback_on_429(self) -> None:
        ogg_bytes = _make_real_ogg_opus_bytes(0.4)
        eng = SmartVoiceEngine(groq_api_key="test-fake-key-only")

        # 1) Primary Groq Whisper API succeeds (auto language detection)
        fake_ok_session = _FakeSession([
            _FakeResponse(200, json_data={"text": "i5 14400F qancha turadi?", "language": "uzbek", "duration": 2.1})
        ])
        with patch("aiohttp.ClientSession", return_value=fake_ok_session):
            res_ok = asyncio.run(eng.transcribe_bytes(ogg_bytes, filename="voice.ogg"))

        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["text"], "i5 14400F qancha turadi?")
        self.assertEqual(res_ok["language"], "uz")
        self.assertTrue(res_ok["backend"].startswith("groq_"))
        self.assertFalse(res_ok["fallback_used"])
        self.assertEqual(len(fake_ok_session.calls), 1)
        self.assertIn("api.groq.com/openai/v1/audio/transcriptions", fake_ok_session.calls[0]["url"])

        # 2) Groq hits HTTP 429 rate limit -> automatic fallback to local faster-whisper!
        fake_429_session = _FakeSession([
            _FakeResponse(429, text_data="rate limit exceeded", headers={"Retry-After": "45"})
        ])
        eng._has_faster_whisper = True
        with patch("aiohttp.ClientSession", return_value=fake_429_session), patch.object(
            eng,
            "_transcribe_local_sync",
            return_value={"ok": True, "text": "TP-Link AX73 dan 5 dona kerak", "language": "uz", "reason": "ok"},
        ) as mock_local:
            res_fb = asyncio.run(eng.transcribe_bytes(ogg_bytes, filename="voice.ogg"))

        self.assertTrue(res_fb["ok"])
        self.assertEqual(res_fb["text"], "TP-Link AX73 dan 5 dona kerak")
        self.assertTrue(res_fb["backend"].startswith("local_faster_whisper_"))
        self.assertTrue(res_fb["fallback_used"])
        self.assertEqual(res_fb["fallback_reason"], "rate_limited")
        self.assertTrue(eng.status()["groq_in_cooldown"])
        mock_local.assert_called_once()

        # 3) Insufficient server RAM -> local fallback safely skipped without OOM
        eng._groq_cooldown_until = 0.0
        eng.groq_key = ""
        with patch("v6.smart_voice.get_process_memory_mb", return_value=920.0):
            res_low_ram = asyncio.run(eng.transcribe_bytes(ogg_bytes, filename="voice.ogg"))
        self.assertFalse(res_low_ram["ok"])
        self.assertEqual(res_low_ram["local_reason"], "insufficient_ram")

    def test_05_four_practical_queries_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store, cards_db, zero_search, v6, _storage = _build_four_supplier_catalog(tmpdir)
            sid = "practical_voice_user"

            # Query 1: "i5 14400F qancha turadi?" -> single product + real verified photo + UZS only + 0 tokens
            q1 = normalize_voice_transcript("i5 14400F qancha turadi?")
            zt1 = zero_search.process_message(q1, session_id=sid, include_admin=False, is_bot_api=False)
            self.assertEqual(zt1.mode, "single_card")
            self.assertTrue(zt1.has_verified_card)
            self.assertIn("14400F", zt1.caption)
            self.assertIn("so'm", zt1.caption)
            self.assertNotIn("$", zt1.caption)
            self.assertEqual(zt1.tokens_used, 0)

            # Simulate storing previous session like live bot does, then immediately run Query 2!
            v6.process_message(q1, session_id=sid, include_admin=False)

            # Query 2: "TP-Link AX73 dan 5 dona kerak." -> MUST NOT be hijacked by Smart Memory (5x i5-14400F)!
            q2 = normalize_voice_transcript("TP-Link AX73 dan 5 dona kerak.")
            mem_check = v6.memory.handle_advanced_followup(store, sid, q2)
            self.assertIsNone(mem_check, "SmartMemory must NOT hijack a new product query with quantity!")
            zt2 = zero_search.process_message(q2, session_id=sid, include_admin=False, is_bot_api=False)
            self.assertEqual(zt2.mode, "single_card")
            self.assertTrue(zt2.has_verified_card)
            self.assertIn("AX73", zt2.caption)
            self.assertIn("5 dona =", zt2.caption)
            self.assertIn("so'm", zt2.caption)
            self.assertNotIn("$", zt2.caption)

            # Query 3: "12 million so‘mga gaming kompyuter yig‘ib ber" -> PC Builder in UZS only + 0 tokens
            q3 = normalize_voice_transcript("12 million so‘mga gaming kompyuter yig‘ib ber")
            zt3 = zero_search.process_message(q3, session_id=sid, include_admin=False, is_bot_api=False)
            self.assertEqual(zt3.mode, "delegate_legacy")
            res3 = v6.process_message(q3, session_id=sid, include_admin=False, uzs_only=True)
            self.assertTrue(res3["should_reply"])
            self.assertTrue(res3.get("is_budget_build"))
            self.assertIn("so'm", res3["reply"])
            self.assertNotIn("$", res3["reply"])
            self.assertIn("14400F", res3["reply"])

            # Query 4: "Epson L15160 parametrlarini yubor" -> full specs + UZS only + real verified photo
            q4 = normalize_voice_transcript("Epson L15160 parametrlarini yubor")
            zt4 = zero_search.process_message(q4, session_id=sid, include_admin=False, is_bot_api=False)
            self.assertEqual(zt4.mode, "single_card")
            self.assertTrue(zt4.has_verified_card)
            self.assertIn("Epson L15160", zt4.caption)
            self.assertIn("Parametrlar", zt4.caption)
            self.assertIn("so'm", zt4.caption)
            self.assertNotIn("$", zt4.caption)

    def test_06_telegram_business_voice_and_disabled_chats(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store, cards_db, zero_search, v6, storage = _build_four_supplier_catalog(tmpdir)

            # Test disabled_chats persistence across reload
            store.disable_chat(777001)
            reloaded = CatalogStore(state_path=os.path.join(tmpdir, "state.json"))
            self.assertTrue(reloaded.is_chat_disabled(777001))
            self.assertFalse(reloaded.is_chat_disabled(777002))

            fake_voice = MagicMock()
            fake_voice.transcribe_bytes = AsyncMock(
                return_value={
                    "ok": True,
                    "text": "i5 14400F qancha turadi?",
                    "language": "uz",
                    "backend": "groq_whisper-large-v3-turbo",
                    "fallback_used": False,
                }
            )
            runner = TelegramBotAPIRunner(
                store=store,
                storage=storage,
                cards_db=cards_db,
                search_engine=zero_search,
                voice_engine=fake_voice,
            )

            # Register active Telegram Business connection (owner user_id = 1001)
            runner._update_business_connection(
                {
                    "id": "biz_conn_1",
                    "user": {"id": 1001},
                    "user_chat_id": 1001,
                    "is_enabled": True,
                    "can_reply": True,
                }
            )

            api_calls = []

            async def _fake_api(session, token, method, payload=None, form=None):
                api_calls.append({"method": method, "payload": payload, "form": form})
                if method == "sendPhoto":
                    return {"ok": True, "result": {"photo": [{"file_id": "fid_14400f"}]}}
                return {"ok": True, "result": {}}

            runner._api_call = _fake_api  # type: ignore[method-assign]
            runner._download_file_bytes = AsyncMock(return_value=b"OggS_fake_voice")  # type: ignore[method-assign]

            # 1) Disabled personal chat -> MUST NOT download audio or call transcribe_bytes!
            asyncio.run(
                runner._handle_message(
                    None,  # type: ignore[arg-type]
                    "fake_tok",
                    {
                        "business_connection_id": "biz_conn_1",
                        "chat": {"id": 777001, "type": "private"},
                        "from": {"id": 777001, "first_name": "DisabledUser"},
                        "voice": {"file_id": "voice_file_1", "mime_type": "audio/ogg"},
                    },
                    is_business=True,
                )
            )
            self.assertEqual(fake_voice.transcribe_bytes.await_count, 0)
            self.assertEqual(len(api_calls), 0)

            # 2) Business owner's own outgoing voice message -> MUST NOT reply!
            asyncio.run(
                runner._handle_message(
                    None,  # type: ignore[arg-type]
                    "fake_tok",
                    {
                        "business_connection_id": "biz_conn_1",
                        "chat": {"id": 777002, "type": "private"},
                        "from": {"id": 1001, "first_name": "Owner"},
                        "voice": {"file_id": "voice_owner", "mime_type": "audio/ogg"},
                    },
                    is_business=True,
                )
            )
            self.assertEqual(fake_voice.transcribe_bytes.await_count, 0)

            # 3) Active Telegram Business customer voice message -> transcribes & replies with real photo + business_connection_id!
            asyncio.run(
                runner._handle_message(
                    None,  # type: ignore[arg-type]
                    "fake_tok",
                    {
                        "business_connection_id": "biz_conn_1",
                        "chat": {"id": 777002, "type": "private"},
                        "from": {"id": 777002, "first_name": "Customer"},
                        "voice": {"file_id": "voice_file_2", "mime_type": "audio/ogg"},
                    },
                    is_business=True,
                )
            )
            self.assertEqual(fake_voice.transcribe_bytes.await_count, 1)
            self.assertTrue(any(c["method"] == "sendPhoto" for c in api_calls))

            # 4) Global auto_reply_enabled = False -> skips voice completely!
            store.auto_reply_enabled = False
            asyncio.run(
                runner._handle_message(
                    None,  # type: ignore[arg-type]
                    "fake_tok",
                    {
                        "chat": {"id": 777003, "type": "private"},
                        "from": {"id": 777003, "first_name": "Customer3"},
                        "voice": {"file_id": "voice_file_3", "mime_type": "audio/ogg"},
                    },
                    is_business=False,
                )
            )
            self.assertEqual(fake_voice.transcribe_bytes.await_count, 1)

            # 5) Telethon voice/audio detector covers voice, audio, and audio/ogg document
            self.assertEqual(_extract_telethon_voice_filename(SimpleNamespace(voice=object(), audio=None, document=None)), "voice.ogg")
            self.assertEqual(
                _extract_telethon_voice_filename(
                    SimpleNamespace(
                        voice=None,
                        audio=None,
                        document=SimpleNamespace(mime_type="audio/ogg"),
                        file=SimpleNamespace(name="note.oga"),
                    )
                ),
                "note.oga",
            )
            self.assertIsNone(
                _extract_telethon_voice_filename(
                    SimpleNamespace(
                        voice=None,
                        audio=None,
                        document=SimpleNamespace(mime_type="application/pdf"),
                        file=SimpleNamespace(name="spec.pdf"),
                    )
                )
            )

    def test_07_no_hardcoded_groq_api_key(self) -> None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for rel in ("v6/smart_voice.py", "bot.py", "tg_bot_api.py", "v6/admin_routes.py", "ai_router.py"):
            with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
                src = f.read()
            self.assertIsNone(re.search(r"gsk_[A-Za-z0-9]{20,}", src), f"Hardcoded Groq key found in {rel}")


if __name__ == "__main__":
    unittest.main()
