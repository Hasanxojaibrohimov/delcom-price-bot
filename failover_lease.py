"""Single-process lease coordinator for a staged AIDelcom failover.
Not a production cutover: both bot runtimes must enforce the lease before use.
"""
import hmac
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TTL = 30
QUARANTINE = 35


class Lease:
    def __init__(self, clock=time.monotonic, quarantine=QUARANTINE):
        self.clock = clock
        self.ready_at = clock() + quarantine
        self.owner = None
        self.token = None
        self.expires = 0
        self.lock = threading.Lock()

    def apply(self, action, owner, token=None):
        with self.lock:
            now = self.clock()
            if now < self.ready_at:
                return {"granted": False, "reason": "startup_quarantine"}
            if now >= self.expires:
                self.owner = self.token = None
            if action == "acquire" and self.owner is None:
                self.owner, self.token = owner, secrets.token_urlsafe(32)
                self.expires = now + TTL
            elif action == "renew" and self.owner == owner and self.token and hmac.compare_digest(self.token, token or ""):
                self.expires = now + TTL
            else:
                return {"granted": False, "reason": "busy_or_invalid"}
            return {"granted": True, "token": self.token, "ttl_seconds": TTL}


def serve():
    secret = os.environ.get("FAILOVER_SHARED_SECRET", "")
    if len(secret) < 32:
        raise SystemExit("FAILOVER_SHARED_SECRET must contain at least 32 characters")
    lease = Lease()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            expected = "Bearer " + secret
            if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected.encode()):
                self.send_error(401)
                return
            if self.path not in ("/acquire", "/renew"):
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                owner, token = data["owner"], data.get("token")
                if not isinstance(owner, str) or not 1 <= len(owner) <= 128:
                    raise ValueError()
                if token is not None and (not isinstance(token, str) or len(token) > 128):
                    raise ValueError()
                result = lease.apply(self.path[1:], owner, token)
            except (ValueError, TypeError, KeyError, AttributeError):
                self.send_error(400)
                return
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()


if __name__ == "__main__":
    serve()
