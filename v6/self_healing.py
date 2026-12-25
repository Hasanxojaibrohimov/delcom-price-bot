"""
Self-Healing, Monitoring, Safe Circuit-Breaker Restart, and Backup/Rollback Engine.

Features:
  - Automatic & manual rotating backups of SQLite DBs + state.json
  - Safe restore/rollback to any previous verified backup snapshot
  - Health Check (Telegram connection, DB integrity, memory RSS, disk, uptime, API limits)
  - Structured error logging to SQLite (system_logs)
  - Bounded circuit-breaker restart tracker (prevents infinite restart/retry loops)
  - Throttled Telegram admin error notifications
"""

from __future__ import annotations

import logging
import os
import resource
import shutil
import sqlite3
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from v6.db import V6Database, utc_now_iso

logger = logging.getLogger("aidelcom-self-healing")


def get_process_memory_mb() -> float:
    """Read current RSS memory in MB cleanly on Linux (/proc/self/status fallback to ru_maxrss)."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 1)
    except Exception:
        pass
    try:
        kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(kb / 1024.0, 1)
    except Exception:
        return 0.0


def get_disk_usage_mb(path: str) -> Dict[str, float]:
    try:
        st = shutil.disk_usage(path)
        return {
            "total_mb": round(st.total / (1024 * 1024), 1),
            "used_mb": round(st.used / (1024 * 1024), 1),
            "free_mb": round(st.free / (1024 * 1024), 1),
        }
    except Exception:
        return {"total_mb": 0.0, "used_mb": 0.0, "free_mb": 0.0}


class CircuitBreaker:
    """Prevents infinite restart or retry loops by bounding failures in a sliding window."""

    def __init__(self, max_failures: int = 3, window_seconds: int = 300, cooldown_seconds: int = 600) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.cooldown_seconds = cooldown_seconds
        self._failures: List[float] = []
        self._opened_until: float = 0.0

    def allow(self) -> bool:
        now = time.time()
        if now < self._opened_until:
            return False
        self._failures = [t for t in self._failures if now - t <= self.window_seconds]
        return len(self._failures) < self.max_failures

    def record_failure(self) -> bool:
        """Record a failure. Returns True if breaker just tripped open."""
        now = time.time()
        self._failures = [t for t in self._failures if now - t <= self.window_seconds]
        self._failures.append(now)
        if len(self._failures) >= self.max_failures:
            self._opened_until = now + self.cooldown_seconds
            return True
        return False

    def record_success(self) -> None:
        self._failures.clear()
        self._opened_until = 0.0

    def status(self) -> Dict[str, Any]:
        now = time.time()
        recent = [t for t in self._failures if now - t <= self.window_seconds]
        is_open = now < self._opened_until
        return {
            "state": "open" if is_open else "closed",
            "recent_failures": len(recent),
            "max_failures": self.max_failures,
            "cooldown_remaining_s": max(0, int(self._opened_until - now)) if is_open else 0,
        }


class SelfHealingManager:
    def __init__(
        self,
        db: V6Database,
        data_dir: str = "data",
        max_backups: int = 12,
        alert_callback: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> None:
        self.db = db
        self.data_dir = data_dir
        self.backup_dir = os.path.join(data_dir, "backups")
        self.max_backups = max_backups
        self.alert_callback = alert_callback
        self.started_at = time.time()
        self.restart_breaker = CircuitBreaker(max_failures=3, window_seconds=300, cooldown_seconds=900)
        self.ai_breaker = CircuitBreaker(max_failures=5, window_seconds=300, cooldown_seconds=300)
        self._last_alert_ts: Dict[str, float] = {}
        os.makedirs(self.backup_dir, exist_ok=True)

    def log_event(self, level: str, module: str, message: str, meta: Optional[Dict[str, Any]] = None) -> None:
        import json

        try:
            with self.db.conn() as c:
                c.execute(
                    "INSERT INTO system_logs (level, module, message, meta_json, created_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        level.upper()[:16],
                        module[:48],
                        str(message)[:1000],
                        json.dumps(meta or {}, ensure_ascii=False)[:2000],
                        utc_now_iso(),
                    ),
                )
                # Keep last 2000 log entries
                c.execute(
                    "DELETE FROM system_logs WHERE id NOT IN (SELECT id FROM system_logs ORDER BY id DESC LIMIT 2000)"
                )
        except Exception as exc:
            logger.debug("Failed persisting system log: %s", exc)

    def get_logs(self, level: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        import json

        lim = max(1, min(500, int(limit)))
        with self.db.conn() as c:
            if level and level.upper() in ("INFO", "WARNING", "ERROR", "CRITICAL"):
                rows = c.execute(
                    "SELECT * FROM system_logs WHERE level=? ORDER BY id DESC LIMIT ?",
                    (level.upper(), lim),
                ).fetchall()
            else:
                rows = c.execute("SELECT * FROM system_logs ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["meta"] = json.loads(d.pop("meta_json", "{}"))
            except Exception:
                d["meta"] = {}
            out.append(d)
        return out

    async def notify_admin_error(self, key: str, message: str, throttle_seconds: int = 300) -> bool:
        """Send a throttled Telegram alert to admin on critical failures."""
        self.log_event("ERROR", key, message)
        now = time.time()
        if now - self._last_alert_ts.get(key, 0.0) < throttle_seconds:
            return False
        self._last_alert_ts[key] = now
        if self.alert_callback is not None:
            try:
                await self.alert_callback(f"🚨 AIDelcom V6 Self-Healing [{key}]:\n{message}")
                return True
            except Exception as exc:
                logger.warning("Admin alert callback failed: %s", exc)
        return False

    def create_backup(self, note: str = "auto") -> Dict[str, Any]:
        """Create an atomic zip backup of SQLite databases and state.json."""
        os.makedirs(self.backup_dir, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_id = f"bkp_{ts}_{int(time.time() * 1000) % 1000:03d}"
        zip_path = os.path.join(self.backup_dir, f"{backup_id}.zip")

        targets = [
            ("aidelcom_v6.db", self.db.db_path),
            ("miniapp.db", os.path.join(self.data_dir, "miniapp.db")),
            ("state.json", os.path.join(self.data_dir, "state.json")),
            ("quotes_log.json", os.path.join(self.data_dir, "quotes_log.json")),
        ]

        tmp_copies: List[str] = []
        try:
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for arcname, src in targets:
                    if not os.path.exists(src):
                        continue
                    if src.endswith(".db"):
                        # Safe SQLite online backup API so WAL state is consistent
                        tmp_db = os.path.join(self.backup_dir, f".tmp_{backup_id}_{arcname}")
                        tmp_copies.append(tmp_db)
                        src_conn = sqlite3.connect(src)
                        dst_conn = sqlite3.connect(tmp_db)
                        try:
                            src_conn.backup(dst_conn)
                        finally:
                            dst_conn.close()
                            src_conn.close()
                        zf.write(tmp_db, arcname=arcname)
                    else:
                        zf.write(src, arcname=arcname)
        finally:
            for p in tmp_copies:
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except OSError:
                    pass

        size_bytes = os.path.getsize(zip_path) if os.path.exists(zip_path) else 0
        now_iso = utc_now_iso()
        with self.db.conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO backup_history (backup_id, path, size_bytes, note, created_at) VALUES (?, ?, ?, ?, ?)",
                (backup_id, zip_path, size_bytes, note[:120], now_iso),
            )

        self._prune_old_backups()
        self.log_event("INFO", "backup", f"Created backup {backup_id} ({size_bytes} bytes)", {"note": note})
        return {
            "backup_id": backup_id,
            "path": zip_path,
            "size_bytes": size_bytes,
            "note": note,
            "created_at": now_iso,
        }

    def _prune_old_backups(self) -> None:
        with self.db.conn() as c:
            rows = c.execute("SELECT backup_id, path FROM backup_history ORDER BY id DESC").fetchall()
            for r in rows[self.max_backups :]:
                try:
                    if os.path.exists(r["path"]):
                        os.remove(r["path"])
                except OSError:
                    pass
                c.execute("DELETE FROM backup_history WHERE backup_id=?", (r["backup_id"],))

    def list_backups(self) -> List[Dict[str, Any]]:
        with self.db.conn() as c:
            rows = c.execute("SELECT * FROM backup_history ORDER BY id DESC LIMIT 30").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["exists"] = os.path.exists(d["path"])
            out.append(d)
        return out

    def rollback_backup(self, backup_id: str) -> Dict[str, Any]:
        """Restore state.json and SQLite DBs from a verified backup zip safely."""
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM backup_history WHERE backup_id=?", (backup_id,)).fetchone()
        if not row or not os.path.exists(row["path"]):
            return {"ok": False, "error": f"Backup '{backup_id}' topilmadi"}

        zip_path = row["path"]
        restored: List[str] = []
        with zipfile.ZipFile(zip_path, "r") as zf:
            # Verify archive integrity first
            bad = zf.testzip()
            if bad is not None:
                return {"ok": False, "error": f"Backup fayli buzilgan: {bad}"}
            allowed = {"state.json", "quotes_log.json", "miniapp.db", "aidelcom_v6.db"}
            for name in zf.namelist():
                if name not in allowed:
                    continue
                target = self.db.db_path if name == "aidelcom_v6.db" else os.path.join(self.data_dir, name)
                tmp_out = target + ".restore_tmp"
                with zf.open(name) as src_f, open(tmp_out, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                os.replace(tmp_out, target)
                restored.append(name)

        self.log_event("WARNING", "rollback", f"Rolled back to backup {backup_id}", {"restored": restored})
        return {"ok": True, "backup_id": backup_id, "restored_files": restored}

    def health_report(
        self,
        tg_connected: bool = False,
        catalog_counts: Optional[Dict[str, int]] = None,
        ai_status: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        db_ok = self.db.integrity_check() == "ok"
        mem_mb = get_process_memory_mb()
        disk = get_disk_usage_mb(self.data_dir if os.path.exists(self.data_dir) else ".")
        uptime_s = int(time.time() - self.started_at)
        warnings: List[str] = []
        if not db_ok:
            warnings.append("SQLite integrity check failed")
        if mem_mb > 750:
            warnings.append(f"High RAM usage: {mem_mb} MB")
        if disk["free_mb"] and disk["free_mb"] < 50:
            warnings.append(f"Low disk space: {disk['free_mb']} MB free")
        if self.restart_breaker.status()["state"] == "open":
            warnings.append("Restart circuit breaker is OPEN")

        return {
            "status": "degraded" if warnings else "healthy",
            "uptime_seconds": uptime_s,
            "telegram_connected": tg_connected,
            "database_ok": db_ok,
            "memory_rss_mb": mem_mb,
            "memory_limit_mb": 1000,
            "disk": disk,
            "catalog_counts": catalog_counts or {},
            "restart_breaker": self.restart_breaker.status(),
            "ai_breaker": self.ai_breaker.status(),
            "ai_limits": ai_status or {},
            "backups_count": len(self.list_backups()),
            "warnings": warnings,
            "checked_at": utc_now_iso(),
        }
