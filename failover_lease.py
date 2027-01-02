"""AIDelcom V7 — Fail-Closed Single-Owner Failover Lease Coordinator & Client.

Provides:
  1. `Lease`: thread-safe in-memory coordinator engine (supports acquire, renew,
     release, primary-ready failback handover, duplicate Telethon session guard,
     monotonic fencing epochs, deduplication claims, and versioned state sync).
  2. `serve()`: standalone HTTP coordinator server (used for local/CI staging
     tests and self-hosted deployments; protocol-compatible with the free
     Cloudflare Workers + D1 coordinator in `cloudflare/failover_coordinator_worker.js`).
  3. `CoordinatorClient` & `FailoverLeaseWatchdog`: fail-closed lease client
     enforced before all Telegram connections, replies, Bot API polling, and
     order writes on both Railway (primary) and Northflank (standby).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

logger = logging.getLogger("aidelcom-failover")

TTL = 30
DEFAULT_LEASE_TTL = 45
MIN_LEASE_TTL = 15
MAX_LEASE_TTL = 120
QUARANTINE = 35
PRIMARY_READY_WINDOW_S = 60.0
MAX_STATE_PAYLOAD_BYTES = 900_000
NAMESPACE_RE = re.compile(r"^[a-z0-9_:-]{1,64}$")
ALLOWED_SLOTS = frozenset({"prod", "staging"})


def session_fingerprint(session_str: str) -> str:
    """Return a short non-reversible SHA-256 fingerprint of a Telethon StringSession.

    Used solely to detect accidental session reuse between Railway and Northflank
    before connecting, preventing Telegram `AuthKeyDuplicatedError`.
    """
    raw = (session_str or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(f"aidelcom-tg-session-fp:{raw}".encode("utf-8")).hexdigest()[:16]


def _clamp_int(raw: Any, default: int, low: int, high: int) -> int:
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, val))


class Lease:
    """Thread-safe single-owner lease, fencing, dedup, and state store."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        quarantine: float = QUARANTINE,
        ttl: int = TTL,
    ) -> None:
        self.clock = clock
        self.default_ttl = max(MIN_LEASE_TTL, int(ttl))
        self.ready_at = clock() + max(0.0, float(quarantine))
        self.owner: Optional[str] = None
        self.instance_id: Optional[str] = None
        self.role: Optional[str] = None
        self.token: Optional[str] = None
        self.session_fp: str = ""
        self.primary_session_fp: str = ""
        self.lease_epoch: int = 0
        self.expires: float = 0.0
        self.updated_at: float = 0.0
        self.primary_ready: bool = False
        self.primary_ready_at: float = 0.0
        self.lock = threading.Lock()
        self._dedup: Dict[str, Tuple[str, int, float]] = {}
        self._state: Dict[str, Dict[str, Any]] = {}

    def _expire_if_needed(self, now: float) -> None:
        if now >= self.expires:
            self.owner = None
            self.instance_id = None
            self.role = None
            self.token = None
            self.session_fp = ""

    def _primary_ready_fresh(self, now: float) -> bool:
        return bool(self.primary_ready and (now - self.primary_ready_at) <= PRIMARY_READY_WINDOW_S)

    def apply(
        self,
        action: str,
        owner: str,
        token: Optional[str] = None,
        *,
        role: Optional[str] = None,
        ttl: Optional[int] = None,
        session_fp: str = "",
        instance_id: str = "",
        ready: bool = True,
    ) -> Dict[str, Any]:
        with self.lock:
            now = self.clock()
            eff_ttl = _clamp_int(ttl, self.default_ttl, MIN_LEASE_TTL, MAX_LEASE_TTL) if ttl is not None else self.default_ttl
            if action == "primary_ready":
                self.primary_ready = bool(ready)
                self.primary_ready_at = now if self.primary_ready else 0.0
                if session_fp:
                    self.primary_session_fp = session_fp[:32]
                self._expire_if_needed(now)
                return {
                    "ok": True,
                    "primary_ready": self.primary_ready,
                    "current_owner": self.owner,
                    "current_role": self.role,
                    "lease_epoch": self.lease_epoch,
                    "now": now,
                }

            if action == "release":
                self._expire_if_needed(now)
                if (
                    self.owner == owner
                    and self.token
                    and token
                    and hmac.compare_digest(self.token, token)
                ):
                    self.owner = None
                    self.instance_id = None
                    self.role = None
                    self.token = None
                    self.session_fp = ""
                    self.expires = 0.0
                    self.updated_at = now
                    return {"released": True, "lease_epoch": self.lease_epoch, "now": now}
                return {"released": False, "reason": "busy_or_invalid", "now": now}

            if now < self.ready_at:
                return {
                    "granted": False,
                    "reason": "startup_quarantine",
                    "quarantine_remaining_s": round(max(0.0, self.ready_at - now), 1),
                    "now": now,
                }

            self._expire_if_needed(now)
            eff_role = role if role in ("primary", "standby") else ("primary" if owner == "railway" else "standby")
            fp = (session_fp or "").strip()[:32]

            if action == "acquire":
                if eff_role == "standby" and fp and self.primary_session_fp and hmac.compare_digest(fp, self.primary_session_fp):
                    return {"granted": False, "reason": "duplicate_telethon_session", "now": now}

                can_acquire = self.owner is None or (
                    self.owner == owner
                    and self.token is not None
                    and bool(token)
                    and hmac.compare_digest(self.token, token or "")
                )
                if not can_acquire:
                    return {
                        "granted": False,
                        "reason": "busy_or_invalid",
                        "current_owner": self.owner,
                        "lease_epoch": self.lease_epoch,
                        "ttl_remaining_s": round(max(0.0, self.expires - now), 1),
                        "now": now,
                    }

                self.owner = owner
                self.instance_id = (instance_id or owner)[:128]
                self.role = eff_role
                self.token = secrets.token_urlsafe(32)
                self.session_fp = fp
                self.lease_epoch += 1
                self.expires = now + eff_ttl
                self.updated_at = now
                if eff_role == "primary":
                    self.primary_ready = False
                    self.primary_ready_at = 0.0
                    if fp:
                        self.primary_session_fp = fp
                return {
                    "granted": True,
                    "owner": self.owner,
                    "instance_id": self.instance_id,
                    "role": self.role,
                    "token": self.token,
                    "lease_epoch": self.lease_epoch,
                    "ttl_seconds": eff_ttl,
                    "expires_at": self.expires,
                    "primary_ready": False,
                    "handover_requested": False,
                    "now": now,
                }

            if action == "renew":
                if (
                    self.owner == owner
                    and self.token is not None
                    and token
                    and hmac.compare_digest(self.token, token)
                ):
                    self.expires = now + eff_ttl
                    self.updated_at = now
                    if self.role == "primary" and fp:
                        self.primary_session_fp = fp
                    p_ready = self._primary_ready_fresh(now)
                    handover = bool(self.role != "primary" and p_ready)
                    return {
                        "granted": True,
                        "owner": self.owner,
                        "role": self.role,
                        "token": self.token,
                        "lease_epoch": self.lease_epoch,
                        "ttl_seconds": eff_ttl,
                        "expires_at": self.expires,
                        "primary_ready": p_ready,
                        "handover_requested": handover,
                        "now": now,
                    }
                return {"granted": False, "reason": "busy_or_invalid", "now": now}

            return {"granted": False, "reason": "busy_or_invalid", "now": now}

    def status(self) -> Dict[str, Any]:
        with self.lock:
            now = self.clock()
            self._expire_if_needed(now)
            active = self.owner is not None
            p_ready = self._primary_ready_fresh(now)
            return {
                "ok": True,
                "active": active,
                "owner": self.owner,
                "instance_id": self.instance_id,
                "role": self.role,
                "lease_epoch": self.lease_epoch,
                "ttl_remaining_s": round(max(0.0, self.expires - now), 1) if active else 0.0,
                "quarantine_remaining_s": round(max(0.0, self.ready_at - now), 1),
                "primary_ready": p_ready,
                "handover_requested": bool(active and self.role != "primary" and p_ready),
                "primary_session_fp_set": bool(self.primary_session_fp),
                "state_versions": {
                    ns: {
                        "version": entry["version"],
                        "sha256": entry["sha256"],
                        "encoding": entry["encoding"],
                        "updated_by": entry["updated_by"],
                        "lease_epoch": entry["lease_epoch"],
                        "updated_at": entry["updated_at"],
                        "payload_bytes": len(entry["payload"]),
                    }
                    for ns, entry in self._state.items()
                },
                "now": now,
            }

    def claim_dedup(
        self,
        key: str,
        owner: str,
        lease_epoch: int,
        token: Optional[str] = None,
        ttl_seconds: int = 3600,
    ) -> Dict[str, Any]:
        with self.lock:
            now = self.clock()
            self._expire_if_needed(now)
            if (
                self.owner != owner
                or (lease_epoch > 0 and self.lease_epoch != lease_epoch)
                or (token and (not self.token or not hmac.compare_digest(self.token, token)))
            ):
                return {"claimed": False, "reason": "lease_not_held", "key": key, "now": now}

            existing = self._dedup.get(key)
            if existing is not None and existing[2] > now:
                return {"claimed": False, "reason": "duplicate", "key": key, "lease_epoch": self.lease_epoch, "now": now}

            eff_ttl = _clamp_int(ttl_seconds, 3600, 60, 86400)
            self._dedup[key] = (owner, self.lease_epoch, now + eff_ttl)
            if len(self._dedup) > 5000:
                expired = [k for k, v in self._dedup.items() if v[2] <= now]
                for k in expired:
                    self._dedup.pop(k, None)
            return {"claimed": True, "reason": "ok", "key": key, "lease_epoch": self.lease_epoch, "now": now}

    def put_state(
        self,
        namespace: str,
        owner: str,
        token: str,
        payload: str,
        encoding: str = "json",
        sha256: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        if not NAMESPACE_RE.match(namespace):
            return 400, {"ok": False, "reason": "invalid_namespace"}
        if not isinstance(payload, str) or len(payload) > MAX_STATE_PAYLOAD_BYTES:
            return 400, {"ok": False, "reason": "invalid_payload"}
        with self.lock:
            now = self.clock()
            self._expire_if_needed(now)
            if self.owner != owner or not self.token or not hmac.compare_digest(self.token, token or ""):
                return 409, {"ok": False, "reason": "lease_not_held", "now": now}
            digest = (sha256 or hashlib.sha256(payload.encode("utf-8")).hexdigest())[:64]
            prev = self._state.get(namespace)
            version = prev["version"] if (prev and prev["sha256"] == digest) else ((prev["version"] + 1) if prev else 1)
            self._state[namespace] = {
                "namespace": namespace,
                "version": version,
                "sha256": digest,
                "encoding": "gzip+base64" if encoding == "gzip+base64" else "json",
                "payload": payload,
                "updated_by": owner,
                "lease_epoch": self.lease_epoch,
                "updated_at": now,
            }
            return 200, {"ok": True, "namespace": namespace, "version": version, "sha256": digest, "updated_at": now}

    def get_state(self, namespace: str, if_none_match: str = "") -> Tuple[int, Dict[str, Any]]:
        if not NAMESPACE_RE.match(namespace):
            return 400, {"ok": False, "reason": "invalid_namespace"}
        with self.lock:
            entry = self._state.get(namespace)
            if not entry:
                return 200, {"ok": True, "found": False, "namespace": namespace}
            if if_none_match and entry["sha256"] == if_none_match:
                return 200, {
                    "ok": True,
                    "found": True,
                    "unchanged": True,
                    "namespace": namespace,
                    "version": entry["version"],
                    "sha256": entry["sha256"],
                    "updated_by": entry["updated_by"],
                    "updated_at": entry["updated_at"],
                }
            return 200, {"ok": True, "found": True, "unchanged": False, **entry}

    def reset(self, quarantine: float = 0.0) -> Dict[str, Any]:
        with self.lock:
            now = self.clock()
            self.ready_at = now + max(0.0, float(quarantine))
            self.owner = None
            self.instance_id = None
            self.role = None
            self.token = None
            self.session_fp = ""
            self.primary_session_fp = ""
            self.expires = 0.0
            self.updated_at = now
            self.primary_ready = False
            self.primary_ready_at = 0.0
            self._dedup.clear()
            self._state.clear()
            return {"ok": True, "quarantine_seconds": quarantine, "now": now}


def create_coordinator_server(
    secret: str,
    host: str = "0.0.0.0",
    port: int = 8080,
    *,
    quarantine: float = QUARANTINE,
    ttl: int = DEFAULT_LEASE_TTL,
    clock: Callable[[], float] = time.monotonic,
) -> Tuple[ThreadingHTTPServer, Dict[str, Lease]]:
    """Build a ThreadingHTTPServer exposing the coordinator REST API (used in staging & tests)."""
    if len(secret) < 32:
        raise ValueError("FAILOVER_SHARED_SECRET must contain at least 32 characters")

    slots: Dict[str, Lease] = {
        "prod": Lease(clock=clock, quarantine=quarantine, ttl=ttl),
        "staging": Lease(clock=clock, quarantine=quarantine, ttl=ttl),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("coordinator http: " + format, *args)

        def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self) -> bool:
            expected = "Bearer " + secret
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode("utf-8"), expected.encode("utf-8"))

        def _read_json(self, max_bytes: int = 16_384) -> Dict[str, Any]:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 0 or size > max_bytes:
                raise ValueError("size")
            if size == 0:
                return {}
            raw = self.rfile.read(size)
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("not_object")
            return data

        def _resolve_slot(self, qs: Dict[str, list[str]], body: Optional[Dict[str, Any]] = None) -> Optional[str]:
            raw = (body.get("slot") if isinstance(body, dict) and isinstance(body.get("slot"), str) else None) or (
                qs.get("slot", ["prod"])[0]
            )
            return raw if raw in ALLOWED_SLOTS else None

        def do_HEAD(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"
            if path in ("/", "/health"):
                self.send_response(200)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self.send_error(404)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path in ("/", "/health"):
                self._send_json(200, {"ok": True, "service": "aidelcom-failover-coordinator", "version": "2.0.0"})
                return
            if not self._check_auth():
                self._send_json(401, {"ok": False, "reason": "unauthorized"})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            slot = self._resolve_slot(qs)
            if not slot:
                self._send_json(400, {"ok": False, "reason": "invalid_slot"})
                return
            lease = slots[slot]
            if path == "/status":
                st = lease.status()
                st["slot"] = slot
                self._send_json(200, st)
                return
            if path.startswith("/state/"):
                ns = urllib.parse.unquote(path[len("/state/") :])
                if_none = (qs.get("if_none_match", [""])[0] or "").strip()
                code, res = lease.get_state(ns, if_none_match=if_none)
                res["slot"] = slot
                self._send_json(code, res)
                return
            self._send_json(404, {"ok": False, "reason": "not_found"})

        def do_PUT(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json(401, {"ok": False, "reason": "unauthorized"})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if not path.startswith("/state/"):
                self._send_json(404, {"ok": False, "reason": "not_found"})
                return
            try:
                data = self._read_json(MAX_STATE_PAYLOAD_BYTES + 8192)
            except (ValueError, TypeError, json.JSONDecodeError):
                self._send_json(400, {"ok": False, "reason": "invalid_json"})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            slot = self._resolve_slot(qs, data)
            if not slot:
                self._send_json(400, {"ok": False, "reason": "invalid_slot"})
                return
            ns = urllib.parse.unquote(path[len("/state/") :])
            payload = data.get("payload")
            if not isinstance(payload, str):
                payload = json.dumps(payload if payload is not None else {}, ensure_ascii=False)
            code, res = slots[slot].put_state(
                ns,
                str(data.get("owner") or "").strip(),
                str(data.get("token") or "").strip(),
                payload,
                encoding=str(data.get("encoding") or "json"),
                sha256=data.get("sha256") if isinstance(data.get("sha256"), str) else None,
            )
            res["slot"] = slot
            self._send_json(code, res)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json(401, {"ok": False, "reason": "unauthorized"})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if path not in ("/acquire", "/renew", "/release", "/primary-ready", "/dedup/claim", "/staging/reset"):
                self._send_json(404, {"ok": False, "reason": "not_found"})
                return
            try:
                data = self._read_json(16_384)
            except (ValueError, TypeError, json.JSONDecodeError):
                self._send_json(400, {"ok": False, "reason": "invalid_json"})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            slot = self._resolve_slot(qs, data)
            if not slot:
                self._send_json(400, {"ok": False, "reason": "invalid_slot"})
                return
            lease = slots[slot]

            if path == "/staging/reset":
                if slot != "staging":
                    self._send_json(403, {"ok": False, "reason": "staging_slot_only"})
                    return
                res = lease.reset(quarantine=float(data.get("quarantine_seconds", 0.0) or 0.0))
                res["slot"] = slot
                self._send_json(200, res)
                return

            if path == "/dedup/claim":
                key = str(data.get("key") or "").strip()
                owner = str(data.get("owner") or "").strip()
                if not key or len(key) > 160 or not owner:
                    self._send_json(400, {"claimed": False, "reason": "invalid_request"})
                    return
                res = lease.claim_dedup(
                    key,
                    owner,
                    int(data.get("lease_epoch") or 0),
                    token=data.get("token") if isinstance(data.get("token"), str) else None,
                    ttl_seconds=int(data.get("ttl_seconds") or 3600),
                )
                res["slot"] = slot
                self._send_json(200, res)
                return

            owner = str(data.get("owner") or "").strip()
            token = data.get("token")
            if path != "/primary-ready" and (not owner or len(owner) > 128):
                self._send_json(400, {"granted": False, "reason": "invalid_owner"})
                return
            if token is not None and (not isinstance(token, str) or len(token) > 128):
                self._send_json(400, {"granted": False, "reason": "invalid_token"})
                return

            action = "primary_ready" if path == "/primary-ready" else path[1:]
            res = lease.apply(
                action,
                owner or "railway",
                token,
                role=data.get("role") if isinstance(data.get("role"), str) else None,
                ttl=data.get("ttl_seconds"),
                session_fp=str(data.get("session_fp") or ""),
                instance_id=str(data.get("instance_id") or ""),
                ready=bool(data.get("ready", True)),
            )
            res["slot"] = slot
            self._send_json(200, res)

    server = ThreadingHTTPServer((host, port), Handler)
    return server, slots


def serve() -> None:
    secret = os.environ.get("FAILOVER_SHARED_SECRET", "")
    if len(secret) < 32:
        raise SystemExit("FAILOVER_SHARED_SECRET must contain at least 32 characters")
    port = int(os.environ.get("PORT", "8080"))
    server, _ = create_coordinator_server(secret, "0.0.0.0", port)
    server.serve_forever()


class CoordinatorClient:
    """Minimal, zero-dependency fail-closed HTTP client for the failover coordinator."""

    def __init__(
        self,
        base_url: str,
        shared_secret: str,
        *,
        slot: str = "prod",
        timeout_s: float = 5.0,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self._secret = (shared_secret or "").strip()
        self.slot = slot if slot in ALLOWED_SLOTS else "prod"
        self.timeout_s = max(1.0, float(timeout_s))

    @property
    def configured(self) -> bool:
        return bool(self.base_url.startswith(("http://", "https://")) and len(self._secret) >= 32)

    def _request_sync(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, str]] = None,
        timeout_s: Optional[float] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        if not self.configured:
            return 0, {"ok": False, "reason": "coordinator_not_configured"}
        params = dict(query or {})
        params.setdefault("slot", self.slot)
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v != ""})
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        headers = {
            "Authorization": f"Bearer {self._secret}",
            "Accept": "application/json",
            "User-Agent": "AIDelcom-V7-Failover/2.0",
        }
        data: Optional[bytes] = None
        if payload is not None:
            body = dict(payload)
            body.setdefault("slot", self.slot)
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout_s or self.timeout_s) as resp:
                raw = resp.read()
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
                return int(resp.status), parsed if isinstance(parsed, dict) else {"ok": False}
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                parsed = {}
            if not isinstance(parsed, dict):
                parsed = {}
            parsed.setdefault("ok", False)
            parsed.setdefault("reason", f"http_{exc.code}")
            return int(exc.code), parsed
        except Exception as exc:
            return 0, {"ok": False, "reason": f"network_error:{type(exc).__name__}"}

    def health(self) -> Tuple[bool, Dict[str, Any]]:
        if not self.base_url:
            return False, {"ok": False, "reason": "missing_url"}
        req = urllib.request.Request(
            f"{self.base_url}/health",
            headers={"User-Agent": "AIDelcom-V7-Failover/2.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                data = json.loads(raw.decode("utf-8")) if raw else {}
                return 200 <= resp.status < 300 and bool(data.get("ok")), data
        except Exception as exc:
            return False, {"ok": False, "reason": type(exc).__name__}

    def status(self) -> Tuple[int, Dict[str, Any]]:
        return self._request_sync("GET", "/status")

    def acquire(
        self,
        owner: str,
        *,
        role: str,
        ttl_seconds: int = DEFAULT_LEASE_TTL,
        session_fp: str = "",
        instance_id: str = "",
        previous_token: str = "",
    ) -> Tuple[int, Dict[str, Any]]:
        body: Dict[str, Any] = {
            "owner": owner,
            "role": role,
            "ttl_seconds": ttl_seconds,
            "session_fp": session_fp,
            "instance_id": instance_id,
        }
        if previous_token:
            body["token"] = previous_token
        return self._request_sync("POST", "/acquire", body)

    def renew(
        self,
        owner: str,
        token: str,
        *,
        ttl_seconds: int = DEFAULT_LEASE_TTL,
        session_fp: str = "",
    ) -> Tuple[int, Dict[str, Any]]:
        return self._request_sync(
            "POST",
            "/renew",
            {"owner": owner, "token": token, "ttl_seconds": ttl_seconds, "session_fp": session_fp},
        )

    def release(self, owner: str, token: str) -> Tuple[int, Dict[str, Any]]:
        return self._request_sync("POST", "/release", {"owner": owner, "token": token})

    def primary_ready(self, owner: str, ready: bool = True, session_fp: str = "") -> Tuple[int, Dict[str, Any]]:
        return self._request_sync(
            "POST",
            "/primary-ready",
            {"owner": owner, "ready": bool(ready), "session_fp": session_fp},
        )

    def claim_dedup(
        self,
        key: str,
        owner: str,
        token: str,
        lease_epoch: int,
        ttl_seconds: int = 3600,
    ) -> Tuple[int, Dict[str, Any]]:
        return self._request_sync(
            "POST",
            "/dedup/claim",
            {
                "key": key,
                "owner": owner,
                "token": token,
                "lease_epoch": lease_epoch,
                "ttl_seconds": ttl_seconds,
            },
        )

    def put_state(
        self,
        namespace: str,
        owner: str,
        token: str,
        payload: str,
        *,
        encoding: str = "json",
        sha256: str = "",
    ) -> Tuple[int, Dict[str, Any]]:
        return self._request_sync(
            "PUT",
            f"/state/{urllib.parse.quote(namespace, safe='')}",
            {
                "owner": owner,
                "token": token,
                "payload": payload,
                "encoding": encoding,
                "sha256": sha256,
            },
            timeout_s=max(self.timeout_s, 12.0),
        )

    def get_state(self, namespace: str, if_none_match: str = "") -> Tuple[int, Dict[str, Any]]:
        return self._request_sync(
            "GET",
            f"/state/{urllib.parse.quote(namespace, safe='')}",
            query={"if_none_match": if_none_match} if if_none_match else None,
            timeout_s=max(self.timeout_s, 12.0),
        )

    def staging_reset(self, quarantine_seconds: float = 0.0) -> Tuple[int, Dict[str, Any]]:
        return self._request_sync(
            "POST",
            "/staging/reset",
            {"slot": "staging", "quarantine_seconds": quarantine_seconds},
        )


class FailoverLeaseWatchdog:
    """Fail-closed runtime guard enforced before all Telegram activity on both servers.

    Invariants:
      - When `enabled=True`, `can_act()` is False until a valid lease is acquired.
      - Any renewal failure, network outage, or lease expiry immediately flips
        `can_act()` to False (fail-closed) and invokes `on_lease_lost`.
      - When `auth_key_duplicated` is flagged, Telegram remains permanently locked
        closed until a distinct Telethon StringSession is configured.
      - Deduplication claims (`claim_dedup`) prevent duplicate replies and orders
        both locally and across failover handovers.
    """

    def __init__(
        self,
        *,
        enabled: bool = False,
        node_id: str = "railway",
        role: str = "primary",
        client: Optional[CoordinatorClient] = None,
        ttl_seconds: int = DEFAULT_LEASE_TTL,
        renew_interval_s: float = 15.0,
        safety_margin_s: float = 8.0,
        session_fp: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.enabled = bool(enabled)
        self.node_id = (node_id or "railway").strip()[:64]
        self.role = role if role in ("primary", "standby") else "primary"
        self.instance_id = f"{self.node_id}:{secrets.token_hex(4)}"
        self.client = client
        self.ttl_seconds = _clamp_int(ttl_seconds, DEFAULT_LEASE_TTL, MIN_LEASE_TTL, MAX_LEASE_TTL)
        self.renew_interval_s = max(2.0, min(float(renew_interval_s), self.ttl_seconds / 2.0))
        self.safety_margin_s = max(2.0, min(float(safety_margin_s), self.ttl_seconds * 0.4))
        self.session_fp = (session_fp or "").strip()[:32]
        self._clock = clock

        self._lock = threading.Lock()
        self._active = not self.enabled
        self._token: str = ""
        self._lease_epoch: int = 0
        self._local_deadline: float = float("inf") if not self.enabled else 0.0
        self._last_renew_ok_at: float = 0.0
        self._last_error: str = ""
        self._consecutive_errors: int = 0
        self._handover_requested: bool = False
        self._handover_draining: bool = False
        self._auth_key_duplicated: bool = False
        self._local_dedup: OrderedDict[str, float] = OrderedDict()

    @classmethod
    def from_env(
        cls,
        *,
        session_str: str = "",
        default_node_id: str = "railway",
        default_role: str = "primary",
    ) -> "FailoverLeaseWatchdog":
        url = (os.environ.get("FAILOVER_COORDINATOR_URL") or "").strip()
        secret = (os.environ.get("FAILOVER_SHARED_SECRET") or "").strip()
        raw_enabled = (os.environ.get("FAILOVER_ENABLED") or "").strip().lower()
        if raw_enabled in ("1", "true", "yes", "on"):
            enabled = True
        elif raw_enabled in ("0", "false", "no", "off"):
            enabled = False
        else:
            enabled = bool(url and len(secret) >= 32)

        slot = (os.environ.get("FAILOVER_SLOT") or "prod").strip().lower()
        node_id = (os.environ.get("FAILOVER_NODE_ID") or default_node_id).strip()
        role = (os.environ.get("FAILOVER_ROLE") or default_role).strip().lower()
        ttl = _clamp_int(os.environ.get("FAILOVER_LEASE_TTL", DEFAULT_LEASE_TTL), DEFAULT_LEASE_TTL, MIN_LEASE_TTL, MAX_LEASE_TTL)
        renew_s = float(os.environ.get("FAILOVER_RENEW_INTERVAL", "15") or "15")
        margin_s = float(os.environ.get("FAILOVER_SAFETY_MARGIN", "8") or "8")
        timeout_s = float(os.environ.get("FAILOVER_HTTP_TIMEOUT", "5") or "5")

        client = CoordinatorClient(url, secret, slot=slot, timeout_s=timeout_s) if url or secret else None
        return cls(
            enabled=enabled,
            node_id=node_id,
            role=role,
            client=client,
            ttl_seconds=ttl,
            renew_interval_s=renew_s,
            safety_margin_s=margin_s,
            session_fp=session_fingerprint(session_str),
        )

    def can_act(self) -> bool:
        """Return True ONLY if this server is authorized to send Telegram replies/orders."""
        with self._lock:
            if self._auth_key_duplicated:
                return False
            if not self.enabled:
                return True
            if not self._active or self._handover_draining:
                return False
            if not self._token:
                return False
            if self._clock() >= self._local_deadline:
                self._active = False
                self._last_error = "local_lease_deadline_expired"
                return False
            return True

    def current_credentials(self) -> Tuple[str, str, int]:
        with self._lock:
            return self.node_id, self._token, self._lease_epoch

    @property
    def handover_requested(self) -> bool:
        with self._lock:
            return self._handover_requested

    def mark_auth_key_duplicated(self) -> None:
        with self._lock:
            self._auth_key_duplicated = True
            self._active = False
            self._last_error = "auth_key_duplicated_error"
            tok = self._token
            self._token = ""
        if self.enabled and self.client and tok:
            try:
                self.client.release(self.node_id, tok)
            except Exception:
                pass

    def force_fail_closed(self, reason: str = "watchdog_fail_closed") -> None:
        with self._lock:
            self._active = False
            self._local_deadline = 0.0
            self._last_error = reason

    def try_acquire_sync(self) -> Tuple[bool, Dict[str, Any]]:
        if not self.enabled:
            return True, {"granted": True, "mode": "disabled"}
        if self._auth_key_duplicated:
            return False, {"granted": False, "reason": "auth_key_duplicated_error"}
        if not self.client or not self.client.configured:
            self.force_fail_closed("coordinator_not_configured")
            return False, {"granted": False, "reason": "coordinator_not_configured"}

        t0 = self._clock()
        with self._lock:
            prev_token = self._token
        code, res = self.client.acquire(
            self.node_id,
            role=self.role,
            ttl_seconds=self.ttl_seconds,
            session_fp=self.session_fp,
            instance_id=self.instance_id,
            previous_token=prev_token,
        )
        if code == 200 and res.get("granted") and res.get("token"):
            ttl = _clamp_int(res.get("ttl_seconds"), self.ttl_seconds, MIN_LEASE_TTL, MAX_LEASE_TTL)
            deadline = t0 + max(5.0, ttl - self.safety_margin_s)
            with self._lock:
                self._active = True
                self._token = str(res["token"])
                self._lease_epoch = int(res.get("lease_epoch") or 0)
                self._local_deadline = deadline
                self._last_renew_ok_at = t0
                self._consecutive_errors = 0
                self._last_error = ""
                self._handover_requested = False
                self._handover_draining = False
            return True, res

        reason = str(res.get("reason") or f"acquire_failed_http_{code}")
        with self._lock:
            self._active = False
            self._local_deadline = 0.0
            self._consecutive_errors += 1
            self._last_error = reason
        return False, res

    def try_renew_sync(self) -> Tuple[bool, Dict[str, Any]]:
        if not self.enabled:
            return True, {"granted": True, "mode": "disabled"}
        if self._auth_key_duplicated or not self.client or not self.client.configured:
            self.force_fail_closed("coordinator_unavailable")
            return False, {"granted": False, "reason": "coordinator_unavailable"}

        with self._lock:
            tok = self._token
        if not tok:
            self.force_fail_closed("no_active_token")
            return False, {"granted": False, "reason": "no_active_token"}

        t0 = self._clock()
        code, res = self.client.renew(
            self.node_id,
            tok,
            ttl_seconds=self.ttl_seconds,
            session_fp=self.session_fp,
        )
        if code == 200 and res.get("granted"):
            ttl = _clamp_int(res.get("ttl_seconds"), self.ttl_seconds, MIN_LEASE_TTL, MAX_LEASE_TTL)
            deadline = t0 + max(5.0, ttl - self.safety_margin_s)
            with self._lock:
                self._active = True
                self._lease_epoch = int(res.get("lease_epoch") or self._lease_epoch)
                self._local_deadline = deadline
                self._last_renew_ok_at = t0
                self._consecutive_errors = 0
                self._last_error = ""
                self._handover_requested = bool(res.get("handover_requested"))
            return True, res

        reason = str(res.get("reason") or f"renew_failed_http_{code}")
        with self._lock:
            self._active = False
            self._token = ""
            self._local_deadline = 0.0
            self._consecutive_errors += 1
            self._last_error = reason
        return False, res

    def release_sync(self) -> bool:
        with self._lock:
            self._handover_draining = True
            self._active = False
            self._local_deadline = 0.0
            tok = self._token
            self._token = ""
        if not self.enabled or not self.client or not self.client.configured or not tok:
            return True
        code, res = self.client.release(self.node_id, tok)
        return code == 200 and bool(res.get("released"))

    def signal_primary_ready_sync(self, ready: bool = True) -> Tuple[bool, Dict[str, Any]]:
        if not self.enabled or not self.client or not self.client.configured:
            return False, {"ok": False, "reason": "not_configured"}
        code, res = self.client.primary_ready(self.node_id, ready=ready, session_fp=self.session_fp)
        return code == 200 and bool(res.get("ok")), res

    def claim_dedup_sync(self, key: str, ttl_seconds: int = 3600) -> bool:
        """Atomically claim a message/order key so it is never processed twice.

        Fail-closed when failover is enabled: if lease is not held or coordinator
        is unreachable, returns False so no duplicate Telegram reply/order is sent.
        """
        norm_key = (key or "").strip()[:160]
        if not norm_key:
            return False
        now = self._clock()

        with self._lock:
            if self._auth_key_duplicated:
                return False
            # Fast local check first
            exp = self._local_dedup.get(norm_key)
            if exp is not None and exp > now:
                return False
            if not self.enabled:
                self._local_dedup[norm_key] = now + max(60.0, float(ttl_seconds))
                self._local_dedup.move_to_end(norm_key)
                while len(self._local_dedup) > 4000:
                    self._local_dedup.popitem(last=False)
                return True

            if not self._active or self._handover_draining or not self._token or now >= self._local_deadline:
                self._active = False
                return False
            tok = self._token
            epoch = self._lease_epoch

        if not self.client or not self.client.configured:
            return False

        code, res = self.client.claim_dedup(norm_key, self.node_id, tok, epoch, ttl_seconds=ttl_seconds)
        if code == 200 and res.get("claimed"):
            with self._lock:
                self._local_dedup[norm_key] = now + max(60.0, float(ttl_seconds))
                self._local_dedup.move_to_end(norm_key)
                while len(self._local_dedup) > 4000:
                    self._local_dedup.popitem(last=False)
            return True

        if res.get("reason") == "lease_not_held" or code in (0, 401, 500, 502, 503, 504):
            # Fail closed on lease loss or coordinator failure!
            if res.get("reason") == "lease_not_held":
                self.force_fail_closed("dedup_lease_not_held")
        return False

    async def claim_dedup(self, key: str, ttl_seconds: int = 3600) -> bool:
        return await asyncio.to_thread(self.claim_dedup_sync, key, ttl_seconds)

    async def try_acquire(self) -> Tuple[bool, Dict[str, Any]]:
        return await asyncio.to_thread(self.try_acquire_sync)

    async def try_renew(self) -> Tuple[bool, Dict[str, Any]]:
        return await asyncio.to_thread(self.try_renew_sync)

    async def release(self) -> bool:
        return await asyncio.to_thread(self.release_sync)

    async def signal_primary_ready(self, ready: bool = True) -> Tuple[bool, Dict[str, Any]]:
        return await asyncio.to_thread(self.signal_primary_ready_sync, ready)

    def status_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            now = self._clock()
            rem = (
                round(max(0.0, self._local_deadline - now), 1)
                if (self.enabled and self._active and self._local_deadline < float("inf"))
                else None
            )
            return {
                "enabled": self.enabled,
                "node_id": self.node_id,
                "role": self.role,
                "instance_id": self.instance_id,
                "slot": self.client.slot if self.client else "prod",
                "coordinator_configured": bool(self.client and self.client.configured),
                "lease_active": bool(self.enabled and self._active and not self._handover_draining and not self._auth_key_duplicated and now < self._local_deadline) if self.enabled else True,
                "can_act": (not self._auth_key_duplicated) if not self.enabled else bool(self._active and not self._handover_draining and not self._auth_key_duplicated and bool(self._token) and now < self._local_deadline),
                "lease_epoch": self._lease_epoch,
                "ttl_seconds": self.ttl_seconds,
                "local_safe_remaining_s": rem,
                "handover_requested": self._handover_requested,
                "handover_draining": self._handover_draining,
                "auth_key_duplicated": self._auth_key_duplicated,
                "consecutive_errors": self._consecutive_errors,
                "last_error": self._last_error,
            }

    async def run_loop(
        self,
        *,
        on_acquired: Optional[Callable[[], Awaitable[None]]] = None,
        on_lost: Optional[Callable[[str], Awaitable[None]]] = None,
        on_handover_requested: Optional[Callable[[], Awaitable[None]]] = None,
        stop_event: Optional[asyncio.Event] = None,
    ) -> None:
        """Background fail-closed lease renewal & recovery loop."""
        if not self.enabled:
            return
        was_active = self.can_act()
        while stop_event is None or not stop_event.is_set():
            try:
                if self._auth_key_duplicated:
                    if was_active and on_lost:
                        await on_lost("auth_key_duplicated_error")
                    was_active = False
                    await asyncio.sleep(5.0)
                    continue

                if self.can_act():
                    ok, res = await self.try_renew()
                    if not ok:
                        reason = str(res.get("reason") or "renew_failed")
                        logger.warning("Failover lease lost (%s): entering fail-closed mode", reason)
                        was_active = False
                        if on_lost:
                            await on_lost(reason)
                    elif res.get("handover_requested") and self.role == "standby":
                        logger.info("Coordinator signaled primary recovery handover!")
                        if on_handover_requested:
                            await on_handover_requested()
                        was_active = False
                        return
                else:
                    if was_active:
                        was_active = False
                        if on_lost:
                            await on_lost(self._last_error or "lease_expired")
                    if self.role == "primary":
                        await self.signal_primary_ready(True)
                    ok, res = await self.try_acquire()
                    if ok:
                        was_active = True
                        logger.info(
                            "Failover lease acquired: node=%s role=%s epoch=%s",
                            self.node_id,
                            self.role,
                            self._lease_epoch,
                        )
                        if on_acquired:
                            await on_acquired()
                    else:
                        logger.debug("Failover lease acquire waiting: %s", res.get("reason"))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Failover watchdog loop error (%s): failing closed", type(exc).__name__)
                self.force_fail_closed(f"loop_error:{type(exc).__name__}")
                if was_active and on_lost:
                    was_active = False
                    try:
                        await on_lost(f"loop_error:{type(exc).__name__}")
                    except Exception:
                        pass

            sleep_s = self.renew_interval_s if self.can_act() else min(5.0, self.renew_interval_s)
            if stop_event is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=sleep_s)
                    break
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(sleep_s)


if __name__ == "__main__":
    serve()
