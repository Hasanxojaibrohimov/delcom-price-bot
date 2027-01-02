"""Northflank passive standby probe. Never starts Telegram or customer jobs."""
import json
import os
import threading
import time
import urllib.request
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PRIMARY = os.getenv("PRIMARY_HEALTH_URL", "https://delcom-ai-agent-production.up.railway.app/health")
PORT = int(os.getenv("PORT", "8080"))
state = {"role": "standby", "telegram_active": False, "auto_failover": False,
         "primary": "unknown", "consecutive_failures": 0, "checked_at": None}
lock = threading.Lock()

def probe():
    while True:
        started = time.monotonic()
        try:
            with urllib.request.urlopen(PRIMARY, timeout=5) as response:
                ok = 200 <= response.status < 300
        except Exception:
            ok = False
        with lock:
            failures = 0 if ok else state["consecutive_failures"] + 1
            state.update(primary="reachable" if ok else ("unreachable" if failures >= 3 else "suspect"),
                         consecutive_failures=failures, checked_at=int(time.time()))
        time.sleep(max(0, 15 - (time.monotonic() - started)))

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.respond(send_body=True)

    def do_HEAD(self):
        self.respond(send_body=False)

    def respond(self, send_body):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path not in ("/", "/health", "/status"):
            self.send_error(404)
            return
        with lock:
            data = dict(state)
        data["ok"] = True
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

if __name__ == "__main__":
    threading.Thread(target=probe, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
