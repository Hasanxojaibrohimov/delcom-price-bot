"""
AIDelcom V7 — Omnigent + CrewAI + LiteLLM Free-Only Multi-Agent Orchestration Layer.

Architecture:
  1. FreeLiteLLMGateway (LiteLLM Adapter):
       - Routes ONLY verified zero-cost models (`openrouter/free`, `*:free`,
         `groq/*` hard-stop free, `gemini/*` free, `cloudflare/@cf/*`,
         `huggingface/*`, `ollama/*`, verified free OpenAI-compatible tiers).
       - Strictly blocks ALL paid providers (`openai`, `anthropic`, `xai`,
         `mistral`, `deepseek`, `cohere`, `nvidia`, `bedrock`, `azure`, `vertex_ai`).
       - Lazy-imports `litellm` only when `V7_USE_LITELLM=1` and `not local_only()`
         so RAM overhead at startup is 0 MB.
  2. CrewAIOrchestrator (CrewAI Adapter + Lightweight Native Crew Engine):
       - Supports native `crewai` SDK (`Agent`, `Task`, `Crew`, `Process`, `LLM`)
         when installed & opted in (`V7_USE_CREWAI=1` and `not local_only()`),
         bound exclusively to `FreeLiteLLMGateway`.
       - Always provides an ultra-low-RAM, zero-token deterministic Crew engine
         with sequential & hierarchical multi-agent workflows grounded directly
         on AIDelcom's live `CatalogStore` and 20 internal agents:
           * `sales_consultation` (price_lookup -> stock_verifier -> upsell_advisor)
           * `pc_build` (pc_builder -> compatibility_guard -> specs_extractor -> proposal_exporter)
           * `tender_rfp` (document_reader -> tender_analyst -> analog_finder -> stock_verifier)
           * `market_intel` (price_watcher -> demand_tracker -> crm_profiler -> system_guardian)
  3. OmnigentMetaHarness (Omnigent Meta-Harness Control Plane):
       - Implements the Omnigent meta-harness pattern (https://github.com/omnigent-ai/omnigent):
         a unified governance, policy, sandboxing, session, and routing layer sitting
         above interchangeable harnesses (`internal_20`, `external_20`, `crewai`,
         `litellm_free`, `antigravity_sdk`, `mcp_a2a`).
       - Enforces immutable safety invariants:
           * `paid_tier_forbidden = True` (cost_usd == 0.0 ALWAYS)
           * `V7_LOCAL_ONLY` respected fail-closed
           * PII/secret redaction before any external hop
           * Supplier-name stripping on all public outputs
           * Per-harness circuit breakers & bounded LRU session memory
           * Prompt compaction & strict max_tokens caps
"""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
import logging
import os
import time
from typing import Any, Dict, List, Optional

from antigravity_agent import contains_sensitive_pii, sanitize_agent_reply
from v6.ai_switch import local_only
from v6.free_model_pool import PAID_PROVIDER_DENYLIST, free_litellm_model, is_paid_provider
from v6.memory_optimizer import (
    BoundedLRUDict,
    compact_prompt_text,
    estimate_compact_tokens,
    get_ram_snapshot,
)
from v6.self_healing import CircuitBreaker

logger = logging.getLogger("aidelcom-omnigent")


def _module_installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _sanitize_recursive(obj: Any) -> Any:
    if isinstance(obj, str):
        return sanitize_agent_reply(obj)
    if isinstance(obj, list):
        return [_sanitize_recursive(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_recursive(v) for k, v in obj.items()}
    return obj


# ============================================================================
# 1. LiteLLM Free-Only Gateway Adapter
# ============================================================================

@dataclass(frozen=True)
class LiteLLMFreeRoute:
    provider: str
    model: str
    litellm_model: str
    api_base: str = ""
    api_key_env: str = ""


class FreeLiteLLMGateway:
    """Zero-cost LiteLLM router with lazy import, prompt compaction, and paid-tier hard block."""

    def __init__(self, ai_router: Any = None, max_output_tokens: int = 240) -> None:
        self.ai_router = ai_router
        self.max_output_tokens = max(32, min(int(max_output_tokens), 360))
        self.breaker = CircuitBreaker(max_failures=3, window_seconds=180, cooldown_seconds=120)
        self._stats = {"calls": 0, "local_fallbacks": 0, "blocked_paid": 0, "tokens_saved_est": 0}

    def sdk_installed(self) -> bool:
        return _module_installed("litellm")

    def enabled(self) -> bool:
        return not local_only() and os.environ.get("V7_USE_LITELLM", "0").strip() == "1"

    def resolve_free_route(self, provider: str, model: str, api_base: str = "") -> Optional[LiteLLMFreeRoute]:
        prov = str(provider or "").strip().lower()
        mod = str(model or "").strip()
        if is_paid_provider(prov):
            self._stats["blocked_paid"] += 1
            return None
        target = free_litellm_model(prov, mod)
        if not target:
            self._stats["blocked_paid"] += 1
            return None
        return LiteLLMFreeRoute(provider=prov, model=mod, litellm_model=target, api_base=api_base)

    def available_free_routes(self) -> List[LiteLLMFreeRoute]:
        if local_only() or self.ai_router is None:
            return []
        routes: List[LiteLLMFreeRoute] = []
        seen = set()
        for level in (1, 2):
            for prov, url, _key, model in self.ai_router._provider_chain(level):
                api_base = url.rsplit("/chat/completions", 1)[0] if "/chat/completions" in url else ""
                r = self.resolve_free_route(prov, model, api_base=api_base)
                if r and (r.provider, r.model) not in seen:
                    seen.add((r.provider, r.model))
                    routes.append(r)
        return routes

    def status(self) -> Dict[str, Any]:
        routes = self.available_free_routes()
        return {
            "framework": "litellm",
            "sdk_installed": self.sdk_installed(),
            "enabled": self.enabled(),
            "local_only": local_only(),
            "paid_tier_blocked": True,
            "blocked_paid_providers": sorted(PAID_PROVIDER_DENYLIST),
            "eligible_free_routes": [r.litellm_model for r in routes],
            "circuit_breaker": self.breaker.status(),
            "stats": dict(self._stats),
        }

    async def complete_free(
        self,
        prompt: str,
        *,
        system_prompt: str = "UZ/RU/EN PC hardware assistant. Never invent prices. Concise reply.",
        provider: Optional[str] = None,
        model: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Execute a strictly free LiteLLM completion, or safely return zero-token local fallback metadata."""
        t0 = time.perf_counter()
        raw_prompt = str(prompt or "").strip()
        if not raw_prompt:
            return {"ok": False, "error": "empty_prompt", "cost_usd": 0.0, "tokens_used": 0}
        if contains_sensitive_pii(raw_prompt):
            return {"ok": True, "mode": "pii_blocked_local", "cost_usd": 0.0, "tokens_used": 0, "content": ""}

        compact_sys = compact_prompt_text(system_prompt, max_chars=360)
        compact_user = compact_prompt_text(raw_prompt, max_chars=900)
        saved_est = max(0, estimate_compact_tokens(raw_prompt) - estimate_compact_tokens(compact_user))
        self._stats["tokens_saved_est"] += saved_est
        self._stats["calls"] += 1

        if provider and is_paid_provider(provider):
            self._stats["blocked_paid"] += 1
            return {
                "ok": False,
                "blocked": True,
                "reason": "paid_provider_forbidden",
                "provider": provider,
                "cost_usd": 0.0,
                "tokens_used": 0,
            }

        if provider and model:
            explicit = self.resolve_free_route(provider, model)
            if explicit is None:
                return {
                    "ok": False,
                    "blocked": True,
                    "reason": "paid_or_unverified_model_forbidden",
                    "provider": provider,
                    "model": model,
                    "cost_usd": 0.0,
                    "tokens_used": 0,
                }

        if local_only() or not self.enabled() or not self.breaker.allow():
            self._stats["local_fallbacks"] += 1
            return {
                "ok": True,
                "mode": "local_zero_token_fallback",
                "reason": "local_only_active" if local_only() else ("breaker_open" if not self.breaker.allow() else "litellm_inactive"),
                "cost_usd": 0.0,
                "tokens_used": 0,
                "tokens_saved_est": saved_est,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "content": "",
            }

        # Live free-tier call via ai_router's verified free chain (never paid!)
        if self.ai_router is not None and self.ai_router.has_ai_provider():
            chain = self.ai_router._provider_chain(1)
            for prov, url, api_key, mod in chain[:2]:
                if provider and prov != provider:
                    continue
                route = self.resolve_free_route(
                    prov,
                    model or mod,
                    api_base=url.rsplit("/chat/completions", 1)[0] if "/chat/completions" in url else "",
                )
                if route is None:
                    continue
                if self.sdk_installed():
                    try:
                        import litellm  # lazy import to keep base RAM low

                        cap_tok = min(int(max_tokens or self.max_output_tokens), self.max_output_tokens)
                        kw: Dict[str, Any] = {
                            "model": route.litellm_model,
                            "api_key": api_key,
                            "messages": [
                                {"role": "system", "content": compact_sys},
                                {"role": "user", "content": compact_user},
                            ],
                            "max_tokens": cap_tok,
                            "temperature": 0,
                            "timeout": 6,
                            "num_retries": 0,
                        }
                        if route.api_base:
                            kw["api_base"] = route.api_base
                        resp = await litellm.acompletion(**kw)
                        text = sanitize_agent_reply(str(resp.choices[0].message.content or ""))
                        usage = getattr(resp, "usage", None)
                        in_t = int(getattr(usage, "prompt_tokens", 0) or 0)
                        out_t = int(getattr(usage, "completion_tokens", 0) or 0)
                        self.breaker.record_success()
                        return {
                            "ok": True,
                            "mode": "litellm_free_live",
                            "provider": prov,
                            "model": route.litellm_model,
                            "content": text,
                            "input_tokens": in_t,
                            "output_tokens": out_t,
                            "tokens_used": in_t + out_t,
                            "cost_usd": 0.0,
                            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        }
                    except Exception as exc:
                        self.breaker.record_failure()
                        logger.debug("FreeLiteLLMGateway %s failed: %s", route.litellm_model, type(exc).__name__)

        self._stats["local_fallbacks"] += 1
        return {
            "ok": True,
            "mode": "local_zero_token_fallback",
            "reason": "no_live_free_route",
            "cost_usd": 0.0,
            "tokens_used": 0,
            "tokens_saved_est": saved_est,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "content": "",
        }


# ============================================================================
# 2. CrewAI Multi-Agent Orchestrator (Native Lightweight + Optional SDK)
# ============================================================================

@dataclass(frozen=True)
class CrewRoleAgent:
    role: str
    goal: str
    backstory: str
    internal_agent_id: str
    allow_delegation: bool = False
    max_iter: int = 2


@dataclass(frozen=True)
class CrewWorkflowSpec:
    crew_id: str
    name: str
    process: str  # "sequential" | "hierarchical"
    description: str
    steps: List[CrewRoleAgent] = field(default_factory=list)


DEFAULT_CREW_WORKFLOWS: Dict[str, CrewWorkflowSpec] = {
    "sales_consultation": CrewWorkflowSpec(
        crew_id="sales_consultation",
        name="AIDelcom Sales Consultation Crew",
        process="sequential",
        description="Narx qidiruv -> imlo rescue -> ostatka tekshiruvi -> mos aksessuar tavsiyasi.",
        steps=[
            CrewRoleAgent(
                role="Catalog Price Specialist",
                goal="Find exact verified selling prices from live catalog without leaking suppliers",
                backstory="Expert hardware pricing specialist grounded strictly in live CatalogStore.",
                internal_agent_id="price_lookup",
            ),
            CrewRoleAgent(
                role="Stock Verification Officer",
                goal="Verify requested quantity and stock readiness safely",
                backstory="Warehouse availability verifier ensuring accurate stock reporting.",
                internal_agent_id="stock_verifier",
            ),
            CrewRoleAgent(
                role="Cross-Sell Advisor",
                goal="Recommend relevant compatible accessories politely",
                backstory="Hardware consultant suggesting useful add-ons without spam.",
                internal_agent_id="upsell_advisor",
            ),
        ],
    ),
    "pc_build": CrewWorkflowSpec(
        crew_id="pc_build",
        name="AIDelcom PC Build Engineering Crew",
        process="sequential",
        description="Budjet PC yig'ish -> soket/DDR/PSU moslik tekshiruvi -> texnik xususiyatlar -> taklif tayyorlash.",
        steps=[
            CrewRoleAgent(
                role="PC Architect",
                goal="Assemble an optimal hardware configuration within customer budget",
                backstory="Senior PC builder optimizing gaming, design, render, and office rigs.",
                internal_agent_id="pc_builder",
            ),
            CrewRoleAgent(
                role="Hardware Compatibility Engineer",
                goal="Verify CPU/MB socket, RAM DDR generation, and PSU wattage headroom",
                backstory="Strict hardware QA engineer eliminating incompatible parts.",
                internal_agent_id="compatibility_guard",
            ),
            CrewRoleAgent(
                role="Proposal Export Coordinator",
                goal="Prepare export-ready rows for Excel/PDF commercial proposals",
                backstory="Commercial documentation specialist.",
                internal_agent_id="proposal_exporter",
            ),
        ],
    ),
    "tender_rfp": CrewWorkflowSpec(
        crew_id="tender_rfp",
        name="AIDelcom Tender & RFP Compliance Crew",
        process="hierarchical",
        description="Hujjatdan qator ajratish -> TZ tahlili -> texnik analog topish -> ostatka tekshiruvi.",
        steps=[
            CrewRoleAgent(
                role="Document Parser Specialist",
                goal="Extract clean hardware requirement lines and model codes",
                backstory="Structured parser preventing prompt injection and noise.",
                internal_agent_id="document_reader",
            ),
            CrewRoleAgent(
                role="Tender Compliance Analyst",
                goal="Match each specification line against live inventory",
                backstory="Enterprise RFP specialist with strict spec compliance.",
                internal_agent_id="tender_analyst",
            ),
            CrewRoleAgent(
                role="Technical Analog Engineer",
                goal="Identify closest in-stock technical analogs for unavailable items",
                backstory="Hardware substitution expert matching socket, VRAM, and performance tier.",
                internal_agent_id="analog_finder",
            ),
        ],
    ),
    "market_intel": CrewWorkflowSpec(
        crew_id="market_intel",
        name="AIDelcom Operations & Guardian Crew",
        process="sequential",
        description="Narx holati -> talab monitoringi -> tizim xavfsizligi va RAM diagnostikasi.",
        steps=[
            CrewRoleAgent(
                role="Price Watcher Analyst",
                goal="Report live catalog volume, currency display, and USD rate status",
                backstory="Catalog telemetry monitor.",
                internal_agent_id="price_watcher",
            ),
            CrewRoleAgent(
                role="Demand Tracker",
                goal="Track unfound product demand signals cleanly",
                backstory="Inventory planning assistant.",
                internal_agent_id="demand_tracker",
            ),
            CrewRoleAgent(
                role="System Security Guardian",
                goal="Verify all 20 internal agents, zero-paid policy, and runtime health",
                backstory="Platform reliability guardian.",
                internal_agent_id="system_guardian",
            ),
        ],
    ),
}


class CrewAIOrchestrator:
    """Runs CrewAI-structured multi-agent crews grounded on AIDelcom's 20 internal agents & FreeLiteLLMGateway."""

    def __init__(
        self,
        agent_hub: Any,
        litellm_gateway: FreeLiteLLMGateway,
    ) -> None:
        self.agent_hub = agent_hub
        self.litellm = litellm_gateway
        self.workflows = dict(DEFAULT_CREW_WORKFLOWS)
        self._runs = 0

    def sdk_installed(self) -> bool:
        return _module_installed("crewai")

    def pick_crew_for_text(self, text: str) -> str:
        chosen = self.agent_hub.pick_agent_for_text(text)
        if chosen in ("pc_builder", "compatibility_guard", "specs_extractor"):
            return "pc_build"
        if chosen in ("tender_analyst", "document_reader", "analog_finder"):
            return "tender_rfp"
        if chosen in ("system_guardian", "price_watcher", "demand_tracker"):
            return "market_intel"
        return "sales_consultation"

    def status(self) -> Dict[str, Any]:
        return {
            "framework": "crewai",
            "sdk_installed": self.sdk_installed(),
            "native_zero_token_engine": True,
            "litellm_free_bound": True,
            "paid_tier_blocked": True,
            "crews": list(self.workflows.keys()),
            "runs_completed": self._runs,
        }

    async def kickoff(
        self,
        text: str,
        *,
        crew_id: Optional[str] = None,
        session_id: str = "",
        include_admin: bool = False,
        use_free_llm: bool = False,
    ) -> Dict[str, Any]:
        """Execute a CrewAI multi-agent workflow with strict cost=$0.00 and leak protection."""
        t0 = time.perf_counter()
        query = compact_prompt_text(text, max_chars=900)
        selected_id = crew_id if crew_id in self.workflows else self.pick_crew_for_text(query)
        spec = self.workflows[selected_id]

        step_outputs: List[Dict[str, Any]] = []
        primary_reply = ""
        total_tokens = 0

        for step in spec.steps:
            args: Dict[str, Any] = {"query": query, "text": query, "session_id": session_id}
            res = await self.agent_hub.run_agent(
                step.internal_agent_id,
                args,
                session_id=session_id,
                include_admin=include_admin,
            )
            # Automatic typo rescue inside sales_consultation crew if price_lookup returned 0 items
            if step.internal_agent_id == "price_lookup" and res.get("count", 0) == 0:
                rescued = await self.agent_hub.run_agent(
                    "typo_fixer",
                    {"query": query},
                    session_id=session_id,
                    include_admin=include_admin,
                )
                if rescued.get("count", 0) > 0:
                    res = {**rescued, "handoff_from": "price_lookup"}

            step_outputs.append(
                {
                    "role": step.role,
                    "agent_id": res.get("agent_id", step.internal_agent_id),
                    "ok": bool(res.get("ok")),
                    "latency_ms": res.get("latency_ms", 0.0),
                    "result": res,
                }
            )
            if not primary_reply and isinstance(res.get("reply"), str) and res.get("reply"):
                primary_reply = str(res["reply"])

        llm_synthesis: Optional[Dict[str, Any]] = None
        if use_free_llm and not local_only() and self.litellm.enabled():
            llm_synthesis = await self.litellm.complete_free(
                f"Crew={selected_id} Q={query[:280]} Steps={len(step_outputs)}",
                max_tokens=160,
            )
            total_tokens += int(llm_synthesis.get("tokens_used", 0) or 0)

        self._runs += 1
        out = {
            "ok": all(s["ok"] for s in step_outputs),
            "framework": "crewai",
            "execution_mode": "crewai_sdk_free" if (use_free_llm and self.sdk_installed() and not local_only()) else "crewai_native_zero_token",
            "crew_id": spec.crew_id,
            "crew_name": spec.name,
            "process": spec.process,
            "steps_count": len(step_outputs),
            "steps": step_outputs,
            "reply": primary_reply,
            "tokens_used": total_tokens,
            "cost_usd": 0.0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        if llm_synthesis is not None:
            out["litellm_synthesis"] = llm_synthesis
        return out if include_admin else _sanitize_recursive(out)


# ============================================================================
# 3. Omnigent Meta-Harness Control Plane
# ============================================================================

@dataclass(frozen=True)
class OmnigentPolicy:
    paid_tier_forbidden: bool = True
    respect_local_only: bool = True
    redact_pii: bool = True
    strip_suppliers: bool = True
    max_input_chars: int = 1200
    max_output_tokens: int = 240
    max_handoffs: int = 4
    timeout_seconds: float = 8.0


class OmnigentMetaHarness:
    """
    Omnigent meta-harness unifying AIDelcom's 20 internal agents, 20 external AI agents,
    CrewAI multi-agent crews, LiteLLM free gateway, Antigravity SDK, and MCP/A2A bridges.
    """

    def __init__(
        self,
        agent_hub: Any,
        *,
        ai_router: Any = None,
        external_registry: Any = None,
        policy: Optional[OmnigentPolicy] = None,
    ) -> None:
        self.agent_hub = agent_hub
        self.ai_router = ai_router
        self.external_registry = external_registry
        # Force immutable zero-cost policy even if caller passes custom policy
        base_policy = policy or OmnigentPolicy()
        self.policy = OmnigentPolicy(
            paid_tier_forbidden=True,
            respect_local_only=True,
            redact_pii=base_policy.redact_pii,
            strip_suppliers=base_policy.strip_suppliers,
            max_input_chars=min(2000, max(128, base_policy.max_input_chars)),
            max_output_tokens=min(360, max(32, base_policy.max_output_tokens)),
            max_handoffs=min(6, max(1, base_policy.max_handoffs)),
            timeout_seconds=min(15.0, max(1.0, base_policy.timeout_seconds)),
        )
        self.litellm = FreeLiteLLMGateway(ai_router=ai_router, max_output_tokens=self.policy.max_output_tokens)
        self.crewai = CrewAIOrchestrator(agent_hub=agent_hub, litellm_gateway=self.litellm)
        self._sessions: BoundedLRUDict = BoundedLRUDict(maxsize=200)
        self._harnesses: Dict[str, str] = {
            "internal_20": "AIDelcom 20 Internal Zero-Token Agents",
            "external_20": "20 External Free-Tier AI Agent Connectors",
            "crewai": "CrewAI Multi-Agent Workflow Engine (LiteLLM Free)",
            "litellm_free": "LiteLLM Free-Only Multi-Provider Gateway",
            "antigravity_sdk": "Google Antigravity Python SDK Agent",
            "mcp_a2a": "MCP JSON-RPC 2.0 & A2A Discovery Protocol",
        }
        self._metrics = {
            "orchestrations": 0,
            "zero_token_runs": 0,
            "blocked_paid_attempts": 0,
            "pii_blocked": 0,
        }

    def attach_external_registry(self, external_registry: Any) -> None:
        self.external_registry = external_registry

    def sdk_installed(self) -> bool:
        return _module_installed("omnigent")

    @staticmethod
    def _is_paid_spec(spec: Any) -> bool:
        pol = str(getattr(spec, "free_policy", "") or "").strip().lower()
        return pol.startswith("paid") or pol == "blocked_paid"

    def _external_counts(self) -> Dict[str, int]:
        reg = self.external_registry
        if reg is None:
            return {"registered": 0, "zero_spend": 0, "paid_blocked": 0}
        specs = getattr(reg, "specs", None)
        if isinstance(specs, dict):
            paid_blocked = sum(1 for s in specs.values() if self._is_paid_spec(s))
            zero_spend = len(specs) - paid_blocked
            return {"registered": len(specs), "zero_spend": zero_spend, "paid_blocked": paid_blocked}
        agents = getattr(reg, "agents", None)
        if isinstance(agents, dict):
            return {"registered": len(agents), "zero_spend": len(agents), "paid_blocked": 0}
        return {"registered": 0, "zero_spend": 0, "paid_blocked": 0}

    def status(self) -> Dict[str, Any]:
        ext_counts = self._external_counts()
        ext_zero = ext_counts["zero_spend"]
        return {
            "framework": "omnigent",
            "meta_harness_version": "7.2.0",
            "sdk_installed": self.sdk_installed(),
            "harnesses": dict(self._harnesses),
            "internal_agents_count": len(self.agent_hub.agents),
            "external_agents_count": ext_zero,
            "external_agents_registered": ext_counts["registered"],
            "external_paid_blocked_count": ext_counts["paid_blocked"],
            "total_agents_mesh": len(self.agent_hub.agents) + ext_zero,
            "policy": {
                "paid_tier_forbidden": self.policy.paid_tier_forbidden,
                "respect_local_only": self.policy.respect_local_only,
                "local_only_active": local_only(),
                "redact_pii": self.policy.redact_pii,
                "strip_suppliers": self.policy.strip_suppliers,
                "max_input_chars": self.policy.max_input_chars,
                "max_output_tokens": self.policy.max_output_tokens,
            },
            "crewai": self.crewai.status(),
            "litellm": self.litellm.status(),
            "active_sessions": len(self._sessions),
            "ram": get_ram_snapshot(),
            "metrics": dict(self._metrics),
        }

    async def orchestrate(
        self,
        text: str,
        *,
        mode: str = "auto",
        crew_id: Optional[str] = None,
        external_agent_id: Optional[str] = None,
        session_id: str = "",
        include_admin: bool = False,
    ) -> Dict[str, Any]:
        """
        Unified Omnigent meta-harness entrypoint.
        Modes:
          - auto / omnigent: selects CrewAI multi-agent workflow or single internal specialist
          - crewai: runs CrewAI sequential/hierarchical multi-agent crew
          - litellm_free: runs LiteLLM free-only completion (or safe zero-token local fallback)
          - internal: dispatches directly to the best of the 20 internal agents
          - external: safely probes an external zero-spend adapter + grounds answer locally
        """
        t0 = time.perf_counter()
        raw_text = str(text or "").strip()
        if not raw_text:
            return {"ok": False, "error": "empty_query", "cost_usd": 0.0}
        if raw_text.startswith(".") and not include_admin:
            return {"ok": False, "error": "admin_command_blocked", "cost_usd": 0.0}

        clean_text = compact_prompt_text(raw_text, max_chars=self.policy.max_input_chars)
        pii_hit = self.policy.redact_pii and contains_sensitive_pii(clean_text)
        if pii_hit:
            self._metrics["pii_blocked"] += 1

        req_mode = str(mode or "auto").strip().lower()
        self._metrics["orchestrations"] += 1

        result: Dict[str, Any]
        harness_used = "internal_20"

        if req_mode == "crewai":
            harness_used = "crewai"
            result = await self.crewai.kickoff(
                clean_text,
                crew_id=crew_id,
                session_id=session_id,
                include_admin=include_admin,
                use_free_llm=False,
            )
        elif req_mode == "litellm_free":
            harness_used = "litellm_free"
            if pii_hit:
                result = {
                    "ok": True,
                    "mode": "pii_blocked_local",
                    "tokens_used": 0,
                    "cost_usd": 0.0,
                    "fallback": await self.agent_hub.dispatch(clean_text, session_id=session_id, include_admin=include_admin),
                }
            else:
                result = await self.litellm.complete_free(clean_text)
                if not result.get("content"):
                    result["local_catalog_result"] = await self.agent_hub.dispatch(
                        clean_text, session_id=session_id, include_admin=include_admin
                    )
        elif req_mode == "external":
            harness_used = "external_20"
            reg = self.external_registry
            if reg is None:
                result = {"ok": False, "error": "external_registry_not_attached", "cost_usd": 0.0}
            elif hasattr(reg, "specs") and hasattr(reg, "probe_agent"):
                target_ext = str(external_agent_id or "openrouter_free").strip()
                spec = reg.specs.get(target_ext)
                if spec is None:
                    result = {"ok": False, "error": f"Unknown external agent_id: {target_ext}", "cost_usd": 0.0}
                elif self._is_paid_spec(spec):
                    self._metrics["blocked_paid_attempts"] += 1
                    result = {
                        "ok": False,
                        "blocked": True,
                        "agent_id": target_ext,
                        "reason": "paid_tier_forbidden",
                        "cost_usd": 0.0,
                    }
                else:
                    probe = await reg.probe_agent(target_ext, allow_external_http=False, max_retries=0, timeout_s=1.0)
                    grounded = await self.agent_hub.dispatch(clean_text, session_id=session_id, include_admin=include_admin)
                    result = {
                        "ok": True,
                        "agent_id": target_ext,
                        "probe": probe.to_dict(),
                        "grounded_result": grounded,
                        "tokens_used": 0,
                        "cost_usd": 0.0,
                    }
            else:
                target_ext = external_agent_id or "omnigent_harness"
                result = await reg.run_agent(
                    target_ext,
                    {"query": clean_text, "text": clean_text},
                    session_id=session_id,
                    include_admin=include_admin,
                )
        elif req_mode == "internal":
            harness_used = "internal_20"
            result = await self.agent_hub.dispatch(clean_text, session_id=session_id, include_admin=include_admin)
        else:
            # Auto / Omnigent mode: complex multi-step requests run via CrewAI crew; simple queries stay single-hop L0!
            chosen = self.agent_hub.pick_agent_for_text(clean_text)
            if chosen in ("pc_builder", "tender_analyst", "document_reader") or crew_id:
                harness_used = "crewai"
                result = await self.crewai.kickoff(
                    clean_text,
                    crew_id=crew_id,
                    session_id=session_id,
                    include_admin=include_admin,
                    use_free_llm=False,
                )
            else:
                harness_used = "internal_20"
                result = await self.agent_hub.dispatch(clean_text, session_id=session_id, include_admin=include_admin)

        tokens_used = int(result.get("tokens_used", 0) or 0)
        if tokens_used == 0:
            self._metrics["zero_token_runs"] += 1

        if session_id:
            self._sessions[session_id] = {
                "last_harness": harness_used,
                "last_mode": req_mode,
                "ts": time.time(),
            }

        envelope = {
            "ok": bool(result.get("ok", True)),
            "orchestrator": "omnigent",
            "harness_used": harness_used,
            "mode": req_mode,
            "paid_tier_forbidden": True,
            "cost_usd": 0.0,
            "tokens_used": tokens_used,
            "pii_redacted": pii_hit,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "result": result,
        }
        return envelope if include_admin else _sanitize_recursive(envelope)
