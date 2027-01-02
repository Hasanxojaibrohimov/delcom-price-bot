"""AIDelcom V7 — Northflank Ultra-Light Standby Probe & Auto-Failover Supervisor.

Designed specifically for Northflank's free/minimal 0.1 vCPU / 256 MB RAM tier:
  - Standby footprint: ~25-35 MB RSS, <0.01 vCPU (zero heavy imports).
  - Probes Railway primary `/health` every 15 seconds.
  - After 3 consecutive failures AND verified coordinator lease availability,
    spawns the low-memory AIDelcom V7 runtime (`bot.py`) which enforces a
    fail-closed exclusive lease, syncs all state from the coordinator, and
    prevents duplicate Telegram replies / AuthKeyDuplicatedError.
  - When Railway recovers (2 consecutive healthy probes or coordinator handover),
    gracefully drains, flushes state, disconnects Telegram, releases the lease,
    and exits the worker subprocess so RAM immediately returns to ~25-35 MB.
  - If required credentials or coordinator config are missing, stays strictly
    in passive standby (never starts Telegram, never causes split-brain).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from failover_lease import CoordinatorClient, session_fingerprint

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [northflank-supervisor] %(message)s",
)
logger = logging.getLogger("northflank-supervisor")

DEFAULT_PRIMARY_URL = "https://delcom-ai-agent-production.up.railway.app/health"
DEFAULT_COORDINATOR_URL = "https://aidelcom-failover-coordinator.xas11220099.workers.dev"


def read_rss_mb(pid: Optional[int] = None) -> float:
    path = f"/proc/{pid}/status" if pid else "/proc/self/status"
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return round(int(parts[1]) / 1024.0, 2)
    except Exception:
        pass
    return 0.0


def read_cgroup_limit_mb() -> Optional[float]:
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = open(path, "r", encoding="utf-8").read().strip()
            if raw.isdigit():
                val = int(raw)
                if 0 < val < (1 << 50):
                    return round(val / (1024.0 * 1024.0), 1)
        except Exception:
            continue
    return None


def probe_http_health(url: str, timeout_s: float = 5.0) -> Tuple[bool, int, str]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AIDelcom-Northflank-Probe/2.0", "Cache-Control": "no-cache"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = int(resp.status)
            if not (200 <= status < 300):
                return False, status, f"http_{status}"
            raw = resp.read(4096)
            try:
                data = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(data, dict) and data.get("ok") is False:
                    return False, status, "health_ok_false"
            except Exception:
                pass
            return True, status, "ok"
    except urllib.error.HTTPError as exc:
        return False, int(exc.code), f"http_{exc.code}"
    except Exception as exc:
        return False, 0, f"err:{type(exc).__name__}"


class NorthflankSupervisor:
    """State machine managing standby probing, failover activation, and failback."""

    def __init__(
        self,
        *,
        primary_url: str = DEFAULT_PRIMARY_URL,
        coordinator_url: str = "",
        shared_secret: str = "",
        slot: str = "prod",
        probe_interval_s: float = 15.0,
        failure_threshold: int = 3,
        recovery_threshold: int = 2,
        auto_failover_env: Optional[str] = None,
        worker_port: int = 8081,
        worker_cmd: Optional[List[str]] = None,
        probe_fn: Optional[Callable[[str, float], Tuple[bool, int, str]]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.primary_url = (primary_url or DEFAULT_PRIMARY_URL).strip()
        self.coordinator_url = (coordinator_url or "").strip().rstrip("/")
        self._shared_secret = (shared_secret or "").strip()
        self.slot = slot if slot in ("prod", "staging") else "prod"
        self.probe_interval_s = max(1.0, float(probe_interval_s))
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_threshold = max(1, int(recovery_threshold))
        self.worker_port = int(worker_port)
        self.worker_cmd = list(worker_cmd) if worker_cmd else [sys.executable, "bot.py"]
        self._probe_fn = probe_fn or probe_http_health
        self._clock = clock

        self.coordinator = (
            CoordinatorClient(self.coordinator_url, self._shared_secret, slot=self.slot, timeout_s=5.0)
            if self.coordinator_url
            else None
        )

        self._tg_api_id = (os.environ.get("TG_API_ID") or os.environ.get("TELEGRAM_API_ID") or "").strip()
        self._tg_api_hash = (os.environ.get("TG_API_HASH") or os.environ.get("TELEGRAM_API_HASH") or "").strip()
        self._tg_session = (os.environ.get("TG_SESSION_BACKUP") or os.environ.get("TG_SESSION") or "").strip()
        self._session_fp = session_fingerprint(self._tg_session)

        raw_auto = (
            auto_failover_env
            if auto_failover_env is not None
            else (os.environ.get("AUTO_FAILOVER_ENABLED") or os.environ.get("FAILOVER_ENABLED") or "")
        ).strip().lower()
        self._explicit_disabled = raw_auto in ("0", "false", "no", "off")

        self._lock = threading.RLock()
        self._worker_proc: Optional[subprocess.Popen] = None
        self._stop_event = threading.Event()
        self._state: Dict[str, Any] = {
            "role": "standby",
            "mode": "passive_standby",
            "telegram_active": False,
            "auto_failover": False,
            "failover_armed": False,
            "missing_env": self._compute_missing_env(),
            "primary": "unknown",
            "primary_http_status": 0,
            "consecutive_failures": 0,
            "consecutive_recoveries": 0,
            "failure_threshold": self.failure_threshold,
            "recovery_threshold": self.recovery_threshold,
            "probe_interval_s": self.probe_interval_s,
            "coordinator_reachable": False,
            "coordinator_owner": None,
            "coordinator_epoch": 0,
            "failover_activations": 0,
            "failback_completions": 0,
            "last_transition": "",
            "last_error": "",
            "checked_at": None,
            "commit_id": (
                os.environ.get("NORTHFLANK_GIT_COMMIT_SHA")
                or os.environ.get("BUILD_COMMIT_SHA")
                or os.environ.get("GIT_COMMIT_SHA")
                or "local"
            )[:7],
        }
        self._refresh_arm_state()

    def _compute_missing_env(self) -> List[str]:
        missing: List[str] = []
        if not self.coordinator_url:
            missing.append("FAILOVER_COORDINATOR_URL")
        if len(self._shared_secret) < 32:
            missing.append("FAILOVER_SHARED_SECRET")
        if not self._tg_api_id:
            missing.append("TG_API_ID")
        if not self._tg_api_hash:
            missing.append("TG_API_HASH")
        if not self._tg_session:
            missing.append("TG_SESSION_BACKUP")
        return missing

    def _refresh_arm_state(self) -> bool:
        missing = self._compute_missing_env()
        armed = (not self._explicit_disabled) and (len(missing) == 0)
        with self._lock:
            self._state["missing_env"] = missing
            self._state["failover_armed"] = armed
            self._state["auto_failover"] = armed
        return armed

    def _worker_running(self) -> bool:
        with self._lock:
            proc = self._worker_proc
        return proc is not None and proc.poll() is None

    def _build_worker_env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "PORT": str(self.worker_port),
                "FAILOVER_ENABLED": "1",
                "FAILOVER_ROLE": "standby",
                "FAILOVER_NODE_ID": os.environ.get("FAILOVER_NODE_ID", "northflank"),
                "FAILOVER_SLOT": self.slot,
                "FAILOVER_COORDINATOR_URL": self.coordinator_url,
                "FAILOVER_SHARED_SECRET": self._shared_secret,
                "LOW_MEMORY_MODE": "1",
                "V7_LOCAL_ONLY": os.environ.get("V7_LOCAL_ONLY", "1"),
                "TG_API_ID": self._tg_api_id,
                "TG_API_HASH": self._tg_api_hash,
                "TG_SESSION": self._tg_session,
                "DATA_DIR": os.environ.get("DATA_DIR", "/tmp/aidelcom_data"),
                "PUBLIC_BASE_URL": os.environ.get(
                    "PUBLIC_BASE_URL",
                    "https://p01--aidelcom-v7-backup--9mhwq7sy2sgr.code.run",
                ),
            }
        )
        return env

    def _start_worker(self) -> bool:
        with self._lock:
            if self._worker_proc is not None and self._worker_proc.poll() is None:
                return True
        try:
            proc = subprocess.Popen(self.worker_cmd, env=self._build_worker_env())
            with self._lock:
                self._worker_proc = proc
                self._state["role"] = "active_failover"
                self._state["mode"] = "active_failover"
                self._state["telegram_active"] = True
                self._state["failover_activations"] += 1
                self._state["last_transition"] = f"activated_failover@{int(time.time())}"
                self._state["last_error"] = ""
            logger.warning("FAILOVER ACTIVATED: spawned low-memory V7 worker pid=%d", proc.pid)
            return True
        except Exception as exc:
            logger.error("Failed to spawn failover worker: %s", exc)
            with self._lock:
                self._state["last_error"] = f"spawn_failed:{type(exc).__name__}"
            return False

    def _stop_worker(self, reason: str) -> None:
        with self._lock:
            proc = self._worker_proc
        if proc is None:
            return
        if proc.poll() is None:
            logger.info("Stopping failover worker pid=%d (reason=%s)", proc.pid, reason)
            try:
                proc.terminate()
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                logger.warning("Failover worker pid=%d did not exit in 15s; killing", proc.pid)
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            except Exception:
                pass
        with self._lock:
            self._worker_proc = None
            self._state["role"] = "standby"
            self._state["mode"] = "armed_standby" if self._state["failover_armed"] else "passive_standby"
            self._state["telegram_active"] = False
            if reason == "failback":
                self._state["failback_completions"] += 1
            self._state["last_transition"] = f"{reason}@{int(time.time())}"

    def step_once(self) -> Dict[str, Any]:
        """Execute one deterministic health probe + coordinator check + state transition."""
        armed = self._refresh_arm_state()

        # Reap exited worker if it self-terminated (e.g. lease lost / handover complete)
        with self._lock:
            proc = self._worker_proc
        if proc is not None and proc.poll() is not None:
            rc = proc.returncode
            logger.info("Failover worker exited cleanly (rc=%s); returning to standby", rc)
            with self._lock:
                self._worker_proc = None
                self._state["role"] = "standby"
                self._state["mode"] = "armed_standby" if armed else "passive_standby"
                self._state["telegram_active"] = False
                self._state["last_transition"] = f"worker_exited_rc_{rc}@{int(time.time())}"

        primary_ok, http_status, probe_detail = self._probe_fn(self.primary_url, 5.0)

        coord_ok = False
        coord_data: Dict[str, Any] = {}
        if self.coordinator and self.coordinator.configured:
            c_code, c_res = self.coordinator.status()
            coord_ok = c_code == 200 and bool(c_res.get("ok"))
            coord_data = c_res if isinstance(c_res, dict) else {}

        with self._lock:
            if primary_ok:
                failures = 0
                recoveries = self._state["consecutive_recoveries"] + 1
                primary_label = "reachable"
            else:
                failures = self._state["consecutive_failures"] + 1
                recoveries = 0
                primary_label = "unreachable" if failures >= self.failure_threshold else "suspect"

            self._state.update(
                primary=primary_label,
                primary_http_status=http_status,
                consecutive_failures=failures,
                consecutive_recoveries=recoveries,
                coordinator_reachable=coord_ok,
                coordinator_owner=coord_data.get("owner") if coord_ok else None,
                coordinator_epoch=int(coord_data.get("lease_epoch") or 0) if coord_ok else 0,
                checked_at=int(time.time()),
            )
            if not primary_ok:
                self._state["last_error"] = probe_detail

        worker_alive = self._worker_running()
        coord_owner = coord_data.get("owner") if coord_ok else None
        coord_active = bool(coord_data.get("active")) if coord_ok else False
        handover_req = bool(coord_data.get("handover_requested")) if coord_ok else False

        # --- Fail-closed guard when coordinator is down ---
        if worker_alive and not coord_ok:
            logger.warning("Coordinator unreachable while active: fail-closed stopping worker!")
            self._stop_worker("coordinator_unreachable_fail_closed")
            return self.get_status()

        # --- Safe Failback when primary recovers ---
        if worker_alive and ((primary_ok and recoveries >= self.recovery_threshold) or (primary_ok and handover_req)):
            logger.info(
                "Primary recovered (recoveries=%d, handover=%s): initiating graceful failback!",
                recoveries,
                handover_req,
            )
            self._stop_worker("failback")
            return self.get_status()

        # --- Safe Failover activation ---
        if (
            not worker_alive
            and armed
            and not primary_ok
            and failures >= self.failure_threshold
            and coord_ok
            and (not coord_active or coord_owner == os.environ.get("FAILOVER_NODE_ID", "northflank"))
        ):
            self._start_worker()
            return self.get_status()

        with self._lock:
            if not self._worker_running():
                self._state["role"] = "standby"
                self._state["mode"] = "armed_standby" if armed else "passive_standby"
                self._state["telegram_active"] = False
        return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            data = dict(self._state)
            proc = self._worker_proc
        sup_ram = read_rss_mb()
        worker_ram = read_rss_mb(proc.pid) if (proc is not None and proc.poll() is None) else 0.0
        data["ok"] = True
        data["supervisor_ram_mb"] = sup_ram
        data["worker_ram_mb"] = worker_ram
        data["total_ram_mb"] = round(sup_ram + worker_ram, 2)
        data["ram_limit_mb"] = read_cgroup_limit_mb() or 256.0
        data["worker_pid"] = proc.pid if (proc is not None and proc.poll() is None) else None
        return data

    def run_probe_loop(self) -> None:
        while not self._stop_event.is_set():
            started = self._clock()
            try:
                self.step_once()
            except Exception as exc:
                logger.exception("Supervisor probe error: %s", exc)
            elapsed = self._clock() - started
            wait_s = max(0.5, self.probe_interval_s - elapsed)
            self._stop_event.wait(timeout=wait_s)

    def shutdown(self) -> None:
        self._stop_event.set()
        self._stop_worker("shutdown")


def create_http_server(supervisor: NorthflankSupervisor, host: str = "0.0.0.0", port: int = 8080) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("http: " + format, *args)

        def do_GET(self) -> None:  # noqa: N802
            self._handle(send_body=True)

        def do_HEAD(self) -> None:  # noqa: N802
            self._handle(send_body=False)

        def do_POST(self) -> None:  # noqa: N802
            self._proxy_if_active()

        def _proxy_if_active(self) -> None:
            if not supervisor._worker_running():
                self.send_error(503, "Standby mode active")
                return
            target = f"http://127.0.0.1:{supervisor.worker_port}{self.path}"
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else None
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in ("host", "content-length", "connection")
            }
            req = urllib.request.Request(target, data=body, headers=headers, method=self.command)
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = resp.read()
                    self.send_response(resp.status)
                    for hk, hv in resp.getheaders():
                        if hk.lower() not in ("transfer-encoding", "connection", "content-length"):
                            self.send_header(hk, hv)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(raw)
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                self.send_response(exc.code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)
            except Exception:
                self.send_error(502, "Worker proxy error")

        def _handle(self, send_body: bool) -> None:
            path = urlsplit(self.path).path.rstrip("/") or "/"
            if path in ("/health", "/status", "/failover/status") or (path == "/" and not supervisor._worker_running()):
                data = supervisor.get_status()
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if send_body:
                    self.wfile.write(body)
                return
            if supervisor._worker_running():
                self._proxy_if_active()
                return
            self.send_error(404)

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    supervisor = NorthflankSupervisor(
        primary_url=os.environ.get("PRIMARY_HEALTH_URL", DEFAULT_PRIMARY_URL),
        coordinator_url=os.environ.get("FAILOVER_COORDINATOR_URL", DEFAULT_COORDINATOR_URL),
        shared_secret=os.environ.get("FAILOVER_SHARED_SECRET", ""),
        slot=os.environ.get("FAILOVER_SLOT", "prod"),
        probe_interval_s=float(os.environ.get("FAILOVER_PROBE_INTERVAL", "15")),
        failure_threshold=int(os.environ.get("FAILOVER_FAILURE_THRESHOLD", "3")),
        recovery_threshold=int(os.environ.get("FAILOVER_RECOVERY_THRESHOLD", "2")),
        worker_port=int(os.environ.get("FAILOVER_WORKER_PORT", "8081")),
    )

    def _on_signal(signum: int, _frame: Any) -> None:
        logger.info("Received signal %d; shutting down supervisor", signum)
        supervisor.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    threading.Thread(target=supervisor.run_probe_loop, daemon=True, name="primary-probe").start()
    server = create_http_server(supervisor, "0.0.0.0", port)
    logger.info(
        "Northflank supervisor listening on :%d (armed=%s, missing_env=%s, primary=%s)",
        port,
        supervisor.get_status()["failover_armed"],
        supervisor.get_status()["missing_env"],
        supervisor.primary_url,
    )
    try:
        server.serve_forever()
    finally:
        supervisor.shutdown()


if __name__ == "__main__":
    main()
