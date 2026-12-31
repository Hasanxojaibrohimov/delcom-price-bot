"""Central coordination for eligible free AI routes.

Never creates credentials, never enables a paid route, and never treats a
configured API key as proof of connectivity. Normal catalog queries stay local.
"""
from dataclasses import replace
import math
import os
import threading
import time

def local_only():
    """Production fails closed, even when a variable is absent or malformed."""
    default = "1" if os.getenv("RAILWAY_ENVIRONMENT") else "0"
    return os.getenv("V7_LOCAL_ONLY", default).strip() != "0"


class AISwitch:
    def __init__(self, cooldown, max_attempts=3):
        self.cooldown = cooldown
        self.max_attempts = max(1, min(int(max_attempts), 3))
        self._lock = threading.Lock()
        self._last_result = {}

    @property
    def team_enabled(self):
        return not local_only() and os.getenv("V7_TEAM_MODE", "0") == "1"

    def record(self, route, ok):
        # Only internal route names and outcomes, never payloads, errors or secrets.
        with self._lock:
            self._last_result[route] = "ok" if ok else "failed"

    def diagnostics(self):
        with self._lock:
            return {"local_only": local_only(), "last_result": dict(self._last_result)}

    @staticmethod
    def usage(db, boot_time):
        """Read recorded inference tokens, keeping local dates and UTC timestamps distinct."""
        from datetime import timezone
        from v6.db import tashkent_today, TASHKENT_TZ
        since = boot_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        start_day = boot_time.astimezone(TASHKENT_TZ).date().isoformat()
        today = tashkent_today()
        with db.conn() as conn:
            row = conn.execute("""
                SELECT SUM(CASE WHEN day=? THEN input_tokens+output_tokens ELSE 0 END),
                       SUM(CASE WHEN created_at>=? THEN input_tokens+output_tokens ELSE 0 END),
                       MAX(CASE WHEN input_tokens+output_tokens>0 THEN created_at END)
                FROM ai_usage_log WHERE day>=?
            """, (today, since, min(start_day, today))).fetchone()
        return {"today_tokens": int(row[0] or 0), "since_start_tokens": int(row[1] or 0),
                "last_token_utc": row[2]}

    def run_local(self, name, fn, *args, **kwargs):
        try:
            result = fn(*args, **kwargs)
        except Exception:
            self.record(name, False)
            raise
        self.record(name, result.get("ok", True) if isinstance(result, dict)
                    else result is not None)
        return result

    def media_allowed(self, name):
        # Preserve the existing opt-in Groq voice and vision routes. No new
        # media destinations or additional providers get photos or audio.
        if name not in ("groq_voice", "groq_vision"):
            return False
        photo_override = False
        if name == "groq_vision" and os.getenv("PHOTO_VISION_FALLBACK", "0").strip() == "1":
            from v6.smart_document import is_photo_vision_override_active
            photo_override = is_photo_vision_override_active()
        if local_only() and not photo_override:
            return False
        with self._lock:
            if photo_override:
                return self.cooldown.get(("groq", name), 0) <= time.monotonic()
            return (os.getenv("V7_GROQ_MEDIA", "1") == "1"
                    and self.cooldown.get(("groq", name), 0) <= time.monotonic())

    def media_result(self, name, ok):
        self.record(name, ok)
        if not ok:
            with self._lock:
                self.cooldown[("groq", name)] = time.monotonic() + 30

    def vision(self, fn, *args, **kwargs):
        if not self.media_allowed("groq_vision"):
            return None
        try:
            result = fn(*args, **kwargs)
        except Exception:
            result = None
        self.media_result("groq_vision", bool(result and result.get("ok")))
        return result

    def order(self, routes):
        # Prefer different services before additional models of the same service.
        if local_only():
            return []
        now = time.monotonic()
        first, rest, seen_routes, seen_providers = [], [], set(), set()
        for route in routes:
            provider, _, _, model = route
            key = (provider, model)
            if key in seen_routes or self.cooldown.get(key, 0) > now:
                continue
            seen_routes.add(key)
            if provider not in seen_providers:
                first.append(route)
                seen_providers.add(provider)
            else:
                rest.append(route)
        return (first + rest)[:self.max_attempts]

    @staticmethod
    def can_team(level, routes, enabled):
        return enabled and level == 2 and len({r[0] for r in routes}) >= 2

    @staticmethod
    def signature(result):
        # Do not treat matching intent alone as agreement on important fields.
        budget = result.budget_usd
        if budget is not None:
            if not math.isfinite(budget) or budget <= 0:
                return None
            budget = round(budget, 2)
        items = tuple(sorted(" ".join(str(x).casefold().split()) for x in result.extracted_items))
        return (result.intent, budget, result.role, result.with_monitor,
                result.with_keyboard, result.with_mouse, tuple(sorted(set(result.selected_ids))), items)

    @classmethod
    def combine(cls, first, second):
        """Two independent model results must agree; otherwise defer to local rules.

        Aggregate the token counts, never publish an invented price or a model's note.
        """
        a, b = cls.signature(first), cls.signature(second)
        same = a is not None and a == b
        usage = dict(
            input_tokens=first.input_tokens + second.input_tokens,
            output_tokens=first.output_tokens + second.output_tokens,
            cost_usd=first.cost_usd + second.cost_usd,
            provider_used="switch:" + first.provider_used + "+" + second.provider_used,
            model_used=first.model_used + "+" + second.model_used,
            ai_notes="",
        )
        if same:
            return replace(first, fallback_reason="two_agent_agreement", **usage)
        # Safe empty intent: caller continues with local catalog, not unverified AI output.
        return type(first)(intent="other", level=max(first.level, second.level),
                           fallback_reason="agent_disagreement_local_review", **usage)

    @staticmethod
    def status(catalog, routes, credentials):
        eligible = {r[0] for r in routes}
        return {name: {"state": "configured_unverified" if name in eligible else
                               ("credential_present_inactive" if credentials.get(name) else "inactive"),
                       "policy": policy}
                for name, policy in catalog.items()}
