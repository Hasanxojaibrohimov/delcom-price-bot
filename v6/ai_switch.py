"""Central coordination for eligible free AI routes.

Never creates credentials, never enables a paid route, and never treats a
configured API key as proof of connectivity. Normal catalog queries stay local.
"""
from dataclasses import replace
import math
import time

class AISwitch:
    def __init__(self, cooldown, max_attempts=3):
        self.cooldown = cooldown
        self.max_attempts = max(1, min(int(max_attempts), 3))

    def order(self, routes):
        # Prefer different services before additional models of the same service.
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
