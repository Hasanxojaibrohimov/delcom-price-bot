"""AIDelcom V7 — Comprehensive 10-Scenario Auto-Failover & Sync Test Suite.

Validates every mandatory requirement:
  1. Railway normal operation & exclusive lease ownership
  2. Northflank standby mode (15s probe interval, 3-failure threshold, no premature activation)
  3. Simulated Railway outage & lease expiry
  4. Northflank safe takeover + Telethon duplicate-session prevention (AuthKeyDuplicatedError guard)
  5. Single-delivery Telegram reply & idempotent order deduplication
  6. Railway recovery & graceful zero-overlap failback
  7. Network outage / coordinator failure / AuthKeyDuplicatedError fail-closed lockdown
  8. Full state synchronization (prices, stocks, cards, settings, Start/Stop, chat blocks, orders, CRM/conversations)
  9. RAM (<256 MB) and CPU optimization + AI Switch & free local agents preserved
 10. Safe recovery across server & coordinator restarts (startup quarantine + crash recovery)
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from catalog import CatalogStore, Product
from failover_lease import (
    CoordinatorClient,
    FailoverLeaseWatchdog,
    Lease,
    QUARANTINE,
    create_coordinator_server,
    session_fingerprint,
)
from failover_sync import FailoverStateSynchronizer
from miniapp_db import MiniAppStorage
from northflank_standby import NorthflankSupervisor
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from v6.db import V6Database
from zero_token_search import ZeroTokenSearchEngine

TEST_SECRET = "A" * 48


class _MockHealthServer:
    """Controllable HTTP server simulating Railway primary /health."""

    def __init__(self) -> None:
        self.healthy = True
        self.hits = 0
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):  # noqa: N802
                parent.hits += 1
                if parent.healthy:
                    body = json.dumps({"ok": True, "version": "7.0.0", "commit_id": "test123"}).encode()
                    self.send_response(200)
                else:
                    body = json.dumps({"ok": False, "error": "simulated_outage"}).encode()
                    self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/health"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TestAIDelcomFailover10Scenarios(unittest.TestCase):
    def setUp(self) -> None:
        self.clock_val = 100.0
        self.coord_server, self.slots = create_coordinator_server(
            TEST_SECRET,
            "127.0.0.1",
            0,
            quarantine=0.0,
            ttl=15,
            clock=lambda: self.clock_val,
        )
        self.coord_port = self.coord_server.server_address[1]
        self.coord_url = f"http://127.0.0.1:{self.coord_port}"
        self.coord_thread = threading.Thread(target=self.coord_server.serve_forever, daemon=True)
        self.coord_thread.start()
        self.mock_primary = _MockHealthServer()
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.mock_primary.close()
        self.coord_server.shutdown()
        self.coord_server.server_close()
        self.tmpdir.cleanup()

    def _make_node(self, node_id: str, role: str, session: str, *, ttl: int = 15) -> FailoverLeaseWatchdog:
        client = CoordinatorClient(self.coord_url, TEST_SECRET, slot="prod", timeout_s=3.0)
        return FailoverLeaseWatchdog(
            enabled=True,
            node_id=node_id,
            role=role,
            client=client,
            ttl_seconds=ttl,
            renew_interval_s=5.0,
            safety_margin_s=3.0,
            session_fp=session_fingerprint(session),
            clock=lambda: self.clock_val,
        )

    # 1. Railway normal ishlashi
    def test_01_railway_normal_operation_exclusive_lease(self) -> None:
        rw = self._make_node("railway", "primary", "session-primary-unique")
        nf = self._make_node("northflank", "standby", "session-backup-unique")

        self.assertFalse(rw.can_act(), "Fail-closed before acquiring lease")
        ok_rw, res_rw = rw.try_acquire_sync()
        self.assertTrue(ok_rw)
        self.assertTrue(rw.can_act())
        self.assertEqual(res_rw["lease_epoch"], 1)

        # Northflank MUST be denied while Railway holds valid lease
        ok_nf, res_nf = nf.try_acquire_sync()
        self.assertFalse(ok_nf)
        self.assertEqual(res_nf["reason"], "busy_or_invalid")
        self.assertFalse(nf.can_act())

        # Renewal keeps Railway active
        self.clock_val += 10.0
        ok_ren, _ = rw.try_renew_sync()
        self.assertTrue(ok_ren)
        self.assertTrue(rw.can_act())

    # 2. Northflank standby rejimi
    def test_02_northflank_standby_mode_and_threshold(self) -> None:
        rw = self._make_node("railway", "primary", "session-primary-unique")
        self.assertTrue(rw.try_acquire_sync()[0])

        os.environ["TG_API_ID"] = "12345"
        os.environ["TG_API_HASH"] = "test_hash"
        os.environ["TG_SESSION_BACKUP"] = "session-backup-unique"
        sup = NorthflankSupervisor(
            primary_url=self.mock_primary.url,
            coordinator_url=self.coord_url,
            shared_secret=TEST_SECRET,
            probe_interval_s=15.0,
            failure_threshold=3,
            recovery_threshold=2,
            auto_failover_env="1",
            worker_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
        )
        try:
            st = sup.step_once()
            self.assertEqual(st["role"], "standby")
            self.assertFalse(st["telegram_active"])
            self.assertEqual(st["primary"], "reachable")
            self.assertEqual(st["consecutive_failures"], 0)
            self.assertTrue(st["failover_armed"])

            # 1 and 2 transient failures must NOT activate failover
            self.mock_primary.healthy = False
            st1 = sup.step_once()
            self.assertEqual(st1["consecutive_failures"], 1)
            self.assertEqual(st1["primary"], "suspect")
            self.assertFalse(st1["telegram_active"])

            st2 = sup.step_once()
            self.assertEqual(st2["consecutive_failures"], 2)
            self.assertEqual(st2["primary"], "suspect")
            self.assertFalse(st2["telegram_active"])
        finally:
            sup.shutdown()

    # 3 & 4. Simulated Railway outage -> 3 failures -> Northflank safe takeover + session guard
    def test_03_04_simulated_outage_and_safe_northflank_takeover(self) -> None:
        rw = self._make_node("railway", "primary", "session-primary-unique")
        self.assertTrue(rw.try_acquire_sync()[0])

        # First verify duplicate Telethon session guard blocks standby with same session!
        nf_dup = self._make_node("northflank", "standby", "session-primary-unique")
        self.clock_val += 20.0  # Simulate primary lease expired
        ok_dup, res_dup = nf_dup.try_acquire_sync()
        self.assertFalse(ok_dup)
        self.assertEqual(res_dup["reason"], "duplicate_telethon_session")
        self.assertFalse(nf_dup.can_act())

        # Re-establish primary lease and test full supervisor 3-failure failover
        self.assertTrue(rw.try_acquire_sync()[0])
        os.environ["TG_API_ID"] = "12345"
        os.environ["TG_API_HASH"] = "test_hash"
        os.environ["TG_SESSION_BACKUP"] = "session-backup-unique"
        sup = NorthflankSupervisor(
            primary_url=self.mock_primary.url,
            coordinator_url=self.coord_url,
            shared_secret=TEST_SECRET,
            probe_interval_s=15.0,
            failure_threshold=3,
            recovery_threshold=2,
            auto_failover_env="1",
            worker_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
        )
        try:
            self.mock_primary.healthy = False
            sup.step_once()  # failure 1
            sup.step_once()  # failure 2
            # Even at failure 3, if primary lease is still active in coordinator, DO NOT spawn!
            st3_busy = sup.step_once()
            self.assertEqual(st3_busy["consecutive_failures"], 3)
            self.assertEqual(st3_busy["primary"], "unreachable")
            self.assertFalse(st3_busy["telegram_active"], "Must not spawn while primary lease is still active")

            # Once primary lease expires, Northflank safely activates failover!
            self.clock_val += 20.0
            st4 = sup.step_once()
            self.assertEqual(st4["role"], "active_failover")
            self.assertTrue(st4["telegram_active"])
            self.assertEqual(st4["failover_activations"], 1)
            self.assertIsNotNone(st4["worker_pid"])

            # Distinct backup session acquires lease cleanly
            nf = self._make_node("northflank", "standby", "session-backup-unique")
            ok_nf, res_nf = nf.try_acquire_sync()
            self.assertTrue(ok_nf)
            self.assertTrue(nf.can_act())
            self.assertGreater(res_nf["lease_epoch"], 1)
        finally:
            sup.shutdown()

    # 5. Single Telegram reply & idempotent order deduplication
    def test_05_single_telegram_reply_and_order_dedup(self) -> None:
        rw = self._make_node("railway", "primary", "session-primary-unique")
        nf = self._make_node("northflank", "standby", "session-backup-unique")
        self.assertTrue(rw.try_acquire_sync()[0])

        # Same Telegram message processed once on active owner, blocked on replay
        self.assertTrue(rw.claim_dedup_sync("tg:dm:999111:42"))
        self.assertFalse(rw.claim_dedup_sync("tg:dm:999111:42"), "Duplicate DM must be blocked")

        # Standby without lease MUST fail closed on dedup claim
        self.assertFalse(nf.claim_dedup_sync("tg:dm:999111:43"))

        # Even after failover to Northflank, already-answered message 42 MUST NOT be answered again!
        self.assertTrue(rw.release_sync())
        self.assertTrue(nf.try_acquire_sync()[0])
        self.assertFalse(nf.claim_dedup_sync("tg:dm:999111:42"), "Cross-failover duplicate reply must be blocked")
        self.assertTrue(nf.claim_dedup_sync("tg:dm:999111:44"), "New message on standby succeeds once")
        self.assertFalse(nf.claim_dedup_sync("tg:dm:999111:44"))

        # Bot API runner blocks calls when lease is inactive
        store = CatalogStore(state_path=os.path.join(self.tmpdir.name, "s.json"))
        storage = MiniAppStorage(db_path=os.path.join(self.tmpdir.name, "m.db"))
        cards = ProductCardsDB(db_path=os.path.join(self.tmpdir.name, "c.db"), cards_dir=os.path.join(self.tmpdir.name, "cards"))
        zs = ZeroTokenSearchEngine(store=store, cards_db=cards)
        runner = TelegramBotAPIRunner(
            store=store, storage=storage, cards_db=cards, search_engine=zs, failover_watchdog=rw
        )
        self.assertFalse(runner._lease_allows_telegram())
        res_blocked = asyncio.run(runner._api_call(None, "fake-tok", "sendMessage", {"chat_id": 1, "text": "hi"}))
        self.assertIsNone(res_blocked)

        # Idempotent order creation prevents duplicate orders on retries/failover
        order_payload = {
            "customer_name": "Ali",
            "tg_user_id": "777",
            "phone": "+998901234567",
            "items": [{"id": "p1", "name": "RTX 4060", "qty": 1, "price_uzs": 4500000}],
            "total_uzs": 4500000,
            "total_usd": 360.0,
            "usd_rate": 12500.0,
            "markup_percent": 10.0,
        }
        o1 = storage.create_order(order_payload)
        o2 = storage.create_order(order_payload)
        self.assertEqual(o1["order_no"], o2["order_no"])
        self.assertTrue(o2.get("duplicate_prevented"))
        self.assertEqual(len(storage.list_orders()), 1)

    # 6. Railway recovery & graceful failback
    def test_06_railway_recovery_and_graceful_failback(self) -> None:
        nf = self._make_node("northflank", "standby", "session-backup-unique")
        rw = self._make_node("railway", "primary", "session-primary-unique")

        # Standby holds lease during outage
        self.assertTrue(nf.try_acquire_sync()[0])
        self.assertTrue(nf.can_act())

        # Railway recovers, signals primary_ready (cannot steal lease while standby holds it!)
        ok_sig, _ = rw.signal_primary_ready_sync(True)
        self.assertTrue(ok_sig)
        self.assertFalse(rw.try_acquire_sync()[0], "Primary must wait for standby to release")

        # Standby renews and sees handover_requested=True
        ok_ren, ren_res = nf.try_renew_sync()
        self.assertTrue(ok_ren)
        self.assertTrue(ren_res["handover_requested"])

        # Standby gracefully releases lease -> Railway acquires cleanly with zero overlap
        self.assertTrue(nf.release_sync())
        self.assertFalse(nf.can_act())
        ok_rw, res_rw = rw.try_acquire_sync()
        self.assertTrue(ok_rw)
        self.assertTrue(rw.can_act())
        self.assertGreater(res_rw["lease_epoch"], 1)

        # Also test supervisor-level failback (2 consecutive healthy probes terminate worker)
        os.environ["TG_API_ID"] = "12345"
        os.environ["TG_API_HASH"] = "test_hash"
        os.environ["TG_SESSION_BACKUP"] = "session-backup-unique"
        sup = NorthflankSupervisor(
            primary_url=self.mock_primary.url,
            coordinator_url=self.coord_url,
            shared_secret=TEST_SECRET,
            failure_threshold=1,
            recovery_threshold=2,
            auto_failover_env="1",
            worker_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
        )
        try:
            self.assertTrue(rw.release_sync())
            self.mock_primary.healthy = False
            st_down = sup.step_once()
            self.assertTrue(st_down["telegram_active"])

            self.mock_primary.healthy = True
            st_rec1 = sup.step_once()
            self.assertTrue(st_rec1["telegram_active"], "Wait for 2nd consecutive recovery probe")
            st_rec2 = sup.step_once()
            self.assertFalse(st_rec2["telegram_active"], "Must return to standby after 2 healthy probes")
            self.assertEqual(st_rec2["role"], "standby")
            self.assertEqual(st_rec2["failback_completions"], 1)
        finally:
            sup.shutdown()

    # 7. Network outage / coordinator unreachable / AuthKeyDuplicatedError fail-closed
    def test_07_network_outage_and_lock_errors_fail_closed(self) -> None:
        # Bad secret -> 401 fail-closed
        bad_client = CoordinatorClient(self.coord_url, "B" * 48, slot="prod", timeout_s=2.0)
        wd_bad = FailoverLeaseWatchdog(enabled=True, node_id="railway", role="primary", client=bad_client)
        self.assertFalse(wd_bad.try_acquire_sync()[0])
        self.assertFalse(wd_bad.can_act())

        # Unreachable coordinator -> fail-closed
        dead_client = CoordinatorClient("http://127.0.0.1:1", TEST_SECRET, slot="prod", timeout_s=1.0)
        wd_dead = FailoverLeaseWatchdog(enabled=True, node_id="railway", role="primary", client=dead_client)
        self.assertFalse(wd_dead.try_acquire_sync()[0])
        self.assertFalse(wd_dead.can_act())

        # Local lease deadline expiry -> fail-closed even without coordinator response!
        rw = self._make_node("railway", "primary", "session-primary-unique", ttl=15)
        self.assertTrue(rw.try_acquire_sync()[0])
        self.assertTrue(rw.can_act())
        self.clock_val += 13.0  # past ttl - safety_margin (15 - 3 = 12s)
        self.assertFalse(rw.can_act(), "Local safety deadline must fail closed automatically")

        # AuthKeyDuplicatedError permanently locks node closed & releases lease
        self.clock_val += 5.0
        self.assertTrue(rw.try_acquire_sync()[0])
        rw.mark_auth_key_duplicated()
        self.assertFalse(rw.can_act())
        self.assertFalse(rw.try_acquire_sync()[0])
        self.assertEqual(rw.status_snapshot()["auth_key_duplicated"], True)

    # 8. Complete state synchronization (prices, stocks, cards, settings, Start/Stop, chat blocks, orders, CRM)
    def test_08_full_state_synchronization_railway_to_northflank(self) -> None:
        rw_dir = os.path.join(self.tmpdir.name, "rw")
        nf_dir = os.path.join(self.tmpdir.name, "nf")
        os.makedirs(rw_dir, exist_ok=True)
        os.makedirs(nf_dir, exist_ok=True)

        rw_store = CatalogStore(state_path=os.path.join(rw_dir, "state.json"))
        rw_mini = MiniAppStorage(db_path=os.path.join(rw_dir, "miniapp.db"))
        rw_v6 = V6Database(db_path=os.path.join(rw_dir, "aidelcom_v6.db"))
        rw_cards = ProductCardsDB(db_path=os.path.join(rw_dir, "cards.db"), cards_dir=os.path.join(rw_dir, "cards"))

        # Mutate every required domain on Railway
        rw_store.markup_percent = 14.5
        rw_store.usd_rate = 12850.0
        rw_store.auto_reply_enabled = False
        rw_store.disable_chat(555001)
        rw_store.disable_chat(555002)
        rw_store.set_source_products(
            "delcom",
            [
                Product(
                    sku="RTX4060-OC",
                    name="ASUS Dual RTX 4060 8GB OC",
                    brand="ASUS",
                    model="RTX 4060 8GB",
                    params="8GB GDDR6",
                    price=335.0,
                    currency="USD",
                    stock="5 dona",
                    source="Delcom",
                    price_type="opt",
                    date="2027-01-02",
                    source_url="https://t.me/delcomuz/123",
                )
            ],
            "2027-01-02 03:00 UTC",
        )
        rw_mini.update_settings({"store_name": "Aidelcom Pro", "phone_1": "+998 90 999 88 77"})
        created_order = rw_mini.create_order(
            {
                "customer_name": "Sardor",
                "tg_user_id": "888222",
                "phone": "+998901112233",
                "items": [{"id": "RTX4060-OC", "name": "ASUS Dual RTX 4060", "qty": 1, "price_uzs": 4900000}],
                "total_uzs": 4900000,
                "total_usd": 381.0,
                "usd_rate": 12850.0,
                "markup_percent": 14.5,
            }
        )
        with rw_v6.conn() as conn:
            conn.execute(
                "INSERT INTO customer_sessions (session_id, customer_id, current_state_json, history_stack_json, last_intent, updated_at) "
                "VALUES ('888222', '888222', '{\"budget\":1000}', '[]', 'pc_build', '2027-01-02T03:00:00Z')"
            )
            conn.execute(
                "INSERT INTO crm_customers (telegram_id, name, username, phone, category, first_seen_at, last_seen_at) "
                "VALUES ('888222', 'Sardor', 'sardor_uz', '+998901112233', 'vip', '2027-01-02T03:00:00Z', '2027-01-02T03:00:00Z')"
            )
        with rw_cards._conn() as conn:
            conn.execute(
                "INSERT INTO product_cards (product_id, canonical_key, brand, model, display_name, category, original_image_url, image_verified, price_uzs, in_stock, updated_at, created_at) "
                "VALUES ('card_rtx4060', 'asus_rtx4060_8gb', 'ASUS', 'RTX 4060', 'ASUS Dual RTX 4060 8GB', 'gpu', 'https://example.com/rtx4060.jpg', 'verified', 4900000, 1, '2027-01-02T03:00:00Z', '2027-01-02T03:00:00Z')"
            )

        rw_wd = self._make_node("railway", "primary", "session-primary-unique")
        self.assertTrue(rw_wd.try_acquire_sync()[0])
        rw_sync = FailoverStateSynchronizer(
            watchdog=rw_wd, store=rw_store, miniapp_storage=rw_mini, v6_db=rw_v6, cards_db=rw_cards
        )
        pushed = rw_sync.push_all_sync(force=True)
        self.assertTrue(all(pushed.values()), f"Expected all namespaces pushed: {pushed}")

        # Now fresh Northflank server pulls everything
        nf_store = CatalogStore(state_path=os.path.join(nf_dir, "state.json"))
        nf_mini = MiniAppStorage(db_path=os.path.join(nf_dir, "miniapp.db"))
        nf_v6 = V6Database(db_path=os.path.join(nf_dir, "aidelcom_v6.db"))
        nf_cards = ProductCardsDB(db_path=os.path.join(nf_dir, "cards.db"), cards_dir=os.path.join(nf_dir, "cards"))
        nf_wd = self._make_node("northflank", "standby", "session-backup-unique")
        nf_sync = FailoverStateSynchronizer(
            watchdog=nf_wd, store=nf_store, miniapp_storage=nf_mini, v6_db=nf_v6, cards_db=nf_cards
        )
        pulled = nf_sync.pull_all_sync(force=True)
        self.assertTrue(all(pulled.values()), f"Expected all namespaces pulled: {pulled}")

        # Verify 100% parity across all synced domains
        self.assertEqual(nf_store.markup_percent, 14.5)
        self.assertEqual(nf_store.usd_rate, 12850.0)
        self.assertFalse(nf_store.auto_reply_enabled)
        self.assertEqual(nf_store.list_disabled_chats(), [555001, 555002])
        self.assertEqual(nf_store.counts()["delcom"], 1)
        self.assertEqual(nf_store.by_source["delcom"][0].sku, "RTX4060-OC")
        self.assertEqual(nf_store.by_source["delcom"][0].price, 335.0)
        self.assertEqual(nf_mini.get_settings()["store_name"], "Aidelcom Pro")
        nf_orders = nf_mini.list_orders()
        self.assertEqual(len(nf_orders), 1)
        self.assertEqual(nf_orders[0]["order_no"], created_order["order_no"])
        with nf_v6.conn() as conn:
            sess = conn.execute("SELECT * FROM customer_sessions WHERE session_id='888222'").fetchone()
            cust = conn.execute("SELECT * FROM crm_customers WHERE telegram_id='888222'").fetchone()
            self.assertIsNotNone(sess)
            self.assertEqual(sess["last_intent"], "pc_build")
            self.assertEqual(cust["category"], "vip")
        nf_card = nf_cards.get_by_id("card_rtx4060")
        self.assertIsNotNone(nf_card)
        self.assertEqual(nf_card["original_image_url"], "https://example.com/rtx4060.jpg")

    # 9. RAM & CPU limits (256 MB RAM / 0.1 vCPU) + AI Switch preserved
    def test_09_ram_budget_under_256mb_and_ai_switch_preserved(self) -> None:
        # Measure standby supervisor RSS in a clean subprocess
        out_sup = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "import northflank_standby as ns; print(ns.read_rss_mb())",
            ],
            text=True,
        ).strip()
        standby_rss_mb = float(out_sup)
        self.assertLess(standby_rss_mb, 60.0, f"Standby supervisor RSS too high: {standby_rss_mb} MB")

        # Measure full bot.py import + catalog load + AI Switch in LOW_MEMORY_MODE=1
        env = dict(os.environ)
        env.update(
            {
                "LOW_MEMORY_MODE": "1",
                "V7_LOCAL_ONLY": "1",
                "TG_API_ID": "12345",
                "TG_API_HASH": "test",
                "TG_SESSION": "",
                "DATA_DIR": os.path.join(self.tmpdir.name, "mem_test"),
            }
        )
        out_bot = subprocess.check_output(
            [
                sys.executable,
                "-c",
                (
                    "import json, bot, northflank_standby as ns; "
                    "bot.load_delcom_json_from_disk(); "
                    "bot.load_r23_from_disk(); "
                    "print(json.dumps({"
                    "'rss_mb': ns.read_rss_mb(), "
                    "'products': bot.store.counts()['total'], "
                    "'local_only': bot.local_only(), "
                    "'voice_local_loaded': bot.v6_engine.voice._has_faster_whisper, "
                    "'agents': len(bot.agent_hub.agents)"
                    "}))"
                ),
            ],
            env=env,
            text=True,
        ).strip()
        metrics = json.loads(out_bot.splitlines()[-1])
        self.assertLess(metrics["rss_mb"], 200.0, f"LOW_MEMORY_MODE bot RSS exceeded 200MB safety target: {metrics}")
        self.assertGreater(metrics["products"], 0)
        self.assertTrue(metrics["local_only"])
        self.assertFalse(metrics["voice_local_loaded"], "faster_whisper must NOT load in LOW_MEMORY_MODE")
        self.assertGreater(metrics["agents"], 0)

    # 10. Safe recovery on coordinator & server restarts (quarantine + state preservation)
    def test_10_restart_quarantine_and_safe_recovery(self) -> None:
        now = [0.0]
        restarted_lease = Lease(clock=lambda: now[0], quarantine=QUARANTINE, ttl=45)
        # Immediately after coordinator restart, BOTH primary and standby are quarantined (fail-closed)
        r1 = restarted_lease.apply("acquire", "railway", role="primary")
        r2 = restarted_lease.apply("acquire", "northflank", role="standby")
        self.assertFalse(r1["granted"])
        self.assertEqual(r1["reason"], "startup_quarantine")
        self.assertFalse(r2["granted"])
        self.assertEqual(r2["reason"], "startup_quarantine")

        # Once quarantine elapses, Railway safely re-acquires
        now[0] = QUARANTINE
        r3 = restarted_lease.apply("acquire", "railway", role="primary")
        self.assertTrue(r3["granted"])
        self.assertEqual(r3["owner"], "railway")


if __name__ == "__main__":
    unittest.main()
