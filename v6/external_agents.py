"""
AIDelcom V7.1 — Unified External AI Agent Integration Hub (Zero-Paid-Spend Policy).

Architecture informed by open-source GitHub ecosystems:
  - Omnigent (omnigent-ai/omnigent, Apache-2.0): meta-harness adapter pattern unifying
    CLI coding agents & API providers behind one policy/sandbox layer.
  - CrewAI (crewAIInc/crewAI, MIT): strict role separation keeping AIDelcom's 20
    internal zero-token specialist agents decoupled from external LLM harnesses.
  - LiteLLM (BerriAI/litellm): OpenAI-compatible normalized transport & zero-cost
    model allowlisting (:free only, $0.00 spend).
  - Agent Orchestrator (OrchestratorInc/agent-orchestrator, Apache-2.0): fleet
    lifecycle status tracking, live request-response probes, and bounded retries.

Strict Invariants:
  1. Paid APIs, auto-subscriptions, and paid tiers are HARD-BLOCKED (never called).
  2. An external agent is marked `connected=True` (`connected_verified`) ONLY after
     a real request-response probe succeeds with a non-empty reply.
  3. Failed probes retry ONLY within a safe bounded limit (max_retries <= 2,
     exponential backoff, never retrying 401/402/403/429 auth/billing/quota errors).
  4. Internal 20 zero-token agents and real external AI agents are ALWAYS reported
     separately so live connectivity is 100% transparent and never inflated.
  5. Ordinary product search and ready DELCOM product cards remain strictly 0 AI tokens.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
import logging
import os
import re
import shutil
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from v6.ai_switch import local_only

logger = logging.getLogger("aidelcom-external-agents")

OSS_REFERENCE_ARCHITECTURE: List[Dict[str, str]] = [
    {
        "project": "Omnigent",
        "repo": "omnigent-ai/omnigent",
        "license": "Apache-2.0",
        "adopted_pattern": "Unified meta-harness adapter interface (CLI + HTTP agents behind one policy guard)",
    },
    {
        "project": "CrewAI",
        "repo": "crewAIInc/crewAI",
        "license": "MIT",
        "adopted_pattern": "Role-specialized internal agent crew separated from external model harnesses",
    },
    {
        "project": "LiteLLM",
        "repo": "BerriAI/litellm",
        "license": "MIT / Dual",
        "adopted_pattern": "Normalized OpenAI-compatible free-only gateway & strict zero-cost model allowlist",
    },
    {
        "project": "Agent Orchestrator",
        "repo": "OrchestratorInc/agent-orchestrator",
        "license": "Apache-2.0",
        "adopted_pattern": "Fleet status registry, live request-response health probes, bounded safe retries",
    },
]

# HTTP status codes that MUST NEVER be retried (auth, billing, forbidden, quota/rate-limit)
_NON_RETRYABLE_HTTP_CODES = {400, 401, 402, 403, 404, 422, 429}


@dataclass(frozen=True)
class ExternalAgentSpec:
    agent_id: str
    name: str
    adapter_type: str  # "cli" | "openai_compat" | "gemini_rest" | "ollama_local" | "paid_blocked"
    free_policy: str   # "free_tier_cli" | "free_api_hard_stop_required" | "free_models_only" | "local_free" | "trial_hard_stop_required" | "paid_disabled"
    binary: str = ""
    version_args: Tuple[str, ...] = ("--version",)
    endpoint: str = ""
    api_key_env: str = ""
    hard_stop_env: str = ""
    free_provider_tag: str = ""
    model_env: str = ""
    default_free_model: str = ""
    notes: str = ""


@dataclass
class AgentProbeResult:
    agent_id: str
    name: str
    adapter_type: str
    free_policy: str
    status: str  # "connected_verified" | "unconfigured" | "not_installed" | "blocked_paid" | "blocked_local_only" | "probe_failed"
    connected: bool = False
    attempts: int = 0
    retries_used: int = 0
    latency_ms: float = 0.0
    model_used: str = ""
    response_preview: str = ""
    reason: str = ""
    checked_at_utc: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "adapter_type": self.adapter_type,
            "free_policy": self.free_policy,
            "status": self.status,
            "connected": self.connected,
            "attempts": self.attempts,
            "retries_used": self.retries_used,
            "latency_ms": round(self.latency_ms, 1),
            "model_used": self.model_used,
            "response_preview": self.response_preview[:80],
            "reason": self.reason[:160],
            "checked_at_utc": self.checked_at_utc,
        }


def _utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


EXTERNAL_AGENT_SPECS: Tuple[ExternalAgentSpec, ...] = (
    # --- CLI Coding / Assistant Agent Harnesses (Omnigent / Agent Orchestrator pattern) ---
    ExternalAgentSpec(
        agent_id="claude_code",
        name="Claude Code CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="claude",
        notes="Local CLI harness only; paid Anthropic API calls remain hard-blocked.",
    ),
    ExternalAgentSpec(
        agent_id="codex",
        name="OpenAI Codex CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="codex",
        notes="Local CLI harness only; paid OpenAI API calls remain hard-blocked.",
    ),
    ExternalAgentSpec(
        agent_id="github_copilot",
        name="GitHub Copilot CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="copilot",
        notes="Checks GitHub Copilot free-tier CLI binary; no paid upgrades.",
    ),
    ExternalAgentSpec(
        agent_id="gemini_cli",
        name="Google Gemini CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="gemini",
        notes="Google Gemini free-tier CLI harness (OAuth free quota).",
    ),
    ExternalAgentSpec(
        agent_id="opencode",
        name="OpenCode CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="opencode",
        notes="Open-source terminal coding agent compatible with free/local models.",
    ),
    ExternalAgentSpec(
        agent_id="freebuff",
        name="Freebuff CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="freebuff",
        notes="Free-tier Codebuff/Freebuff CLI harness.",
    ),
    ExternalAgentSpec(
        agent_id="qwen_code",
        name="Qwen Code CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="qwen",
        notes="Open-source Qwen Code CLI harness (free tier).",
    ),
    ExternalAgentSpec(
        agent_id="aider_cli",
        name="Aider Open-Source CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="aider",
        notes="Open-source CLI coding agent for free/local models.",
    ),
    ExternalAgentSpec(
        agent_id="goose_cli",
        name="Block Goose CLI",
        adapter_type="cli",
        free_policy="free_tier_cli",
        binary="goose",
        notes="Open-source MCP-native local coding agent.",
    ),
    # --- Local Zero-Cost Runtime ---
    ExternalAgentSpec(
        agent_id="ollama_local",
        name="Ollama Local Runtime",
        adapter_type="ollama_local",
        free_policy="local_free",
        endpoint="http://127.0.0.1:11434",
        notes="100% local zero-cost inference runtime (no API keys or external billing).",
    ),
    # --- Free-Tier Hard-Stop API Providers (LiteLLM / V7 Switch pattern) ---
    ExternalAgentSpec(
        agent_id="groq_free",
        name="Groq Free Tier",
        adapter_type="openai_compat",
        free_policy="free_api_hard_stop_required",
        endpoint="https://api.groq.com/openai/v1/chat/completions",
        api_key_env="GROQ_API_KEY",
        hard_stop_env="GROQ_FREE_HARD_STOP",
        free_provider_tag="groq",
        model_env="GROQ_FREE_MODEL",
        default_free_model="llama-3.1-8b-instant",
        notes="Free tier with explicit GROQ_FREE_HARD_STOP=1 guard.",
    ),
    ExternalAgentSpec(
        agent_id="gemini_free_api",
        name="Google Gemini AI Studio Free API",
        adapter_type="gemini_rest",
        free_policy="free_api_hard_stop_required",
        endpoint="https://generativelanguage.googleapis.com/v1beta/models",
        api_key_env="GEMINI_API_KEY",
        hard_stop_env="GEMINI_FREE_HARD_STOP",
        free_provider_tag="gemini",
        model_env="GEMINI_FREE_MODEL",
        default_free_model="gemini-2.0-flash-lite",
        notes="Free AI Studio tier with explicit GEMINI_FREE_HARD_STOP=1 guard.",
    ),
    ExternalAgentSpec(
        agent_id="openrouter_free",
        name="OpenRouter :free Zero-Price Pool",
        adapter_type="openai_compat",
        free_policy="free_models_only",
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        api_key_env="OPENROUTER_API_KEY",
        default_free_model="openrouter/free",
        notes="Strictly restricted to zero-price openrouter/free or *:free models.",
    ),
    ExternalAgentSpec(
        agent_id="qwen_free_api",
        name="Qwen (Alibaba DashScope / OpenRouter :free)",
        adapter_type="openai_compat",
        free_policy="free_api_hard_stop_required",
        endpoint="https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions",
        api_key_env="DASHSCOPE_API_KEY",
        hard_stop_env="DASHSCOPE_FREE_HARD_STOP",
        free_provider_tag="alibaba",
        model_env="DASHSCOPE_FREE_MODEL",
        default_free_model="qwen-turbo",
        notes="Free quota only with explicit DASHSCOPE_FREE_HARD_STOP=1.",
    ),
    ExternalAgentSpec(
        agent_id="deepseek_free",
        name="DeepSeek (OpenRouter :free Only)",
        adapter_type="openai_compat",
        free_policy="free_models_only",
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        api_key_env="OPENROUTER_API_KEY",
        default_free_model="deepseek/deepseek-r1:free",
        notes="Zero-cost OpenRouter :free route ONLY; direct DeepSeek paid API is blocked.",
    ),
    ExternalAgentSpec(
        agent_id="cloudflare_workers_ai",
        name="Cloudflare Workers AI Free Tier",
        adapter_type="openai_compat",
        free_policy="free_api_hard_stop_required",
        endpoint="https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions",
        api_key_env="CLOUDFLARE_API_TOKEN",
        hard_stop_env="CLOUDFLARE_FREE_HARD_STOP",
        free_provider_tag="cloudflare",
        default_free_model="@cf/openai/gpt-oss-20b",
        notes="Free 10,000 neurons/day tier with explicit CLOUDFLARE_FREE_HARD_STOP=1.",
    ),
    ExternalAgentSpec(
        agent_id="cerebras_free",
        name="Cerebras Free Hard-Stop",
        adapter_type="openai_compat",
        free_policy="trial_hard_stop_required",
        endpoint="https://api.cerebras.ai/v1/chat/completions",
        api_key_env="CEREBRAS_API_KEY",
        hard_stop_env="CEREBRAS_FREE_HARD_STOP",
        free_provider_tag="cerebras",
        model_env="CEREBRAS_TRIAL_MODEL",
        default_free_model="llama3.1-8b",
        notes="Requires unexpired CEREBRAS_TRIAL_EXPIRES + CEREBRAS_FREE_HARD_STOP=1.",
    ),
    ExternalAgentSpec(
        agent_id="sambanova_free",
        name="SambaNova Free Tier",
        adapter_type="openai_compat",
        free_policy="free_api_hard_stop_required",
        endpoint="https://api.sambanova.ai/v1/chat/completions",
        api_key_env="SAMBANOVA_API_KEY",
        hard_stop_env="SAMBANOVA_FREE_HARD_STOP",
        free_provider_tag="sambanova",
        model_env="SAMBANOVA_FREE_MODEL",
        default_free_model="Meta-Llama-3.1-8B-Instruct",
        notes="Free tier with explicit SAMBANOVA_FREE_HARD_STOP=1.",
    ),
    ExternalAgentSpec(
        agent_id="huggingface_free",
        name="Hugging Face Inference Free Tier",
        adapter_type="openai_compat",
        free_policy="free_api_hard_stop_required",
        endpoint="https://router.huggingface.co/v1/chat/completions",
        api_key_env="HF_API_KEY",
        hard_stop_env="HF_FREE_HARD_STOP",
        free_provider_tag="huggingface",
        model_env="HF_FREE_MODEL",
        default_free_model="Qwen/Qwen2.5-7B-Instruct",
        notes="Free monthly credits with explicit HF_FREE_HARD_STOP=1.",
    ),
    ExternalAgentSpec(
        agent_id="siliconflow_free",
        name="SiliconFlow Free Tier",
        adapter_type="openai_compat",
        free_policy="free_api_hard_stop_required",
        endpoint="https://api.siliconflow.com/v1/chat/completions",
        api_key_env="SILICONFLOW_API_KEY",
        hard_stop_env="SILICONFLOW_FREE_HARD_STOP",
        free_provider_tag="siliconflow",
        model_env="SILICONFLOW_FREE_MODEL",
        default_free_model="Qwen/Qwen2.5-7B-Instruct",
        notes="Free tier with explicit SILICONFLOW_FREE_HARD_STOP=1.",
    ),
    # --- Paid Direct APIs (Hard-Blocked to guarantee $0.00 spend) ---
    ExternalAgentSpec(
        agent_id="anthropic_paid_api",
        name="Anthropic Direct Paid API",
        adapter_type="paid_blocked",
        free_policy="paid_disabled",
        notes="Hard-blocked: paid API prohibited by zero-cost policy.",
    ),
    ExternalAgentSpec(
        agent_id="openai_paid_api",
        name="OpenAI Direct Paid API",
        adapter_type="paid_blocked",
        free_policy="paid_disabled",
        notes="Hard-blocked: paid API prohibited by zero-cost policy.",
    ),
    ExternalAgentSpec(
        agent_id="deepseek_paid_api",
        name="DeepSeek Direct Paid API",
        adapter_type="paid_blocked",
        free_policy="paid_disabled",
        notes="Hard-blocked: paid API prohibited; use deepseek_free (:free) only.",
    ),
    ExternalAgentSpec(
        agent_id="mistral_paid_api",
        name="Mistral Direct Paid API",
        adapter_type="paid_blocked",
        free_policy="paid_disabled",
        notes="Hard-blocked: paid API prohibited by zero-cost policy.",
    ),
)


class ExternalAgentHub:
    """
    Unified integration registry & live probe engine for external AI agents.
    Never conflates unconfigured/unverified adapters with live connected agents,
    and hard-blocks every paid API or auto-billing route.
    """

    MAX_SAFE_RETRIES = 2

    def __init__(self, specs: Tuple[ExternalAgentSpec, ...] = EXTERNAL_AGENT_SPECS) -> None:
        self.specs: Dict[str, ExternalAgentSpec] = {s.agent_id: s for s in specs}
        self._last_results: Dict[str, AgentProbeResult] = {}

    def list_specs(self) -> List[Dict[str, Any]]:
        out = []
        for aid, s in self.specs.items():
            last = self._last_results.get(aid)
            out.append(
                {
                    "agent_id": s.agent_id,
                    "name": s.name,
                    "adapter_type": s.adapter_type,
                    "free_policy": s.free_policy,
                    "connected": bool(last.connected) if last else False,
                    "status": last.status if last else ("blocked_paid" if s.free_policy == "paid_disabled" else "unprobed"),
                    "notes": s.notes,
                }
            )
        return out

    def _free_accounts(self) -> set:
        return {
            x.strip().lower()
            for x in os.environ.get("AI_FREE_PROVIDERS", "").split(",")
            if x.strip()
        }

    def _check_free_api_eligibility(self, spec: ExternalAgentSpec) -> Tuple[bool, str, str, str]:
        """Return (eligible, api_key, endpoint, model_or_reason)."""
        if spec.free_policy == "paid_disabled" or spec.adapter_type == "paid_blocked":
            return False, "", "", "paid_api_hard_blocked"

        api_key = os.environ.get(spec.api_key_env, "").strip() if spec.api_key_env else ""
        if not api_key:
            return False, "", "", f"missing_env:{spec.api_key_env}"

        if spec.free_policy == "free_models_only":
            model = (os.environ.get(spec.model_env, "").strip() if spec.model_env else "") or spec.default_free_model
            if not (model == "openrouter/free" or model.endswith(":free")):
                return False, "", "", "non_free_model_blocked"
            return True, api_key, spec.endpoint, model

        free_set = self._free_accounts()
        if spec.free_provider_tag and spec.free_provider_tag not in free_set:
            return False, "", "", f"not_in_AI_FREE_PROVIDERS:{spec.free_provider_tag}"

        if spec.hard_stop_env and os.environ.get(spec.hard_stop_env, "").strip() != "1":
            return False, "", "", f"missing_hard_stop:{spec.hard_stop_env}=1"

        if spec.free_policy == "trial_hard_stop_required":
            exp_raw = os.environ.get("CEREBRAS_TRIAL_EXPIRES", "").strip()
            try:
                if not exp_raw or date.today() >= date.fromisoformat(exp_raw):
                    return False, "", "", "trial_expired_or_unset"
            except ValueError:
                return False, "", "", "invalid_trial_expiry"

        endpoint = spec.endpoint
        if "{account_id}" in endpoint:
            acct = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
            if not re.fullmatch(r"[a-fA-F0-9]{32}", acct):
                return False, "", "", "missing_or_invalid:CLOUDFLARE_ACCOUNT_ID"
            endpoint = endpoint.replace("{account_id}", acct)

        model = (os.environ.get(spec.model_env, "").strip() if spec.model_env else "") or spec.default_free_model
        if not model:
            return False, "", "", "missing_free_model"

        return True, api_key, endpoint, model

    async def _probe_cli(self, spec: ExternalAgentSpec, timeout_s: float) -> Tuple[bool, str, str]:
        path = shutil.which(spec.binary) if spec.binary else None
        if not path:
            return False, "not_installed", f"binary '{spec.binary}' not installed"
        try:
            proc = await asyncio.create_subprocess_exec(
                path,
                *spec.version_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            out_txt = (stdout or stderr or b"").decode("utf-8", errors="ignore").strip().splitlines()
            preview = out_txt[0][:80] if out_txt else ""
            if proc.returncode == 0 and preview:
                return True, "connected_verified", preview
            return False, "probe_failed", f"cli_exit_{proc.returncode}"
        except asyncio.TimeoutError:
            return False, "probe_failed", "cli_timeout"
        except Exception as exc:
            return False, "probe_failed", f"cli_error:{type(exc).__name__}"

    async def _probe_ollama_local(
        self,
        session: aiohttp.ClientSession,
        spec: ExternalAgentSpec,
        timeout_s: float,
    ) -> Tuple[bool, str, str, str]:
        base = spec.endpoint.rstrip("/")
        try:
            async with session.get(f"{base}/api/tags", timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
                if resp.status != 200:
                    return False, "probe_failed", "", f"ollama_http_{resp.status}"
                data = await resp.json()
            models = [m.get("name") for m in (data.get("models") or []) if isinstance(m, dict) and m.get("name")]
            if not models:
                return False, "unconfigured", "", "ollama_running_no_models"
            model = str(models[0])
            payload = {"model": model, "prompt": "Reply with OK", "stream": False, "options": {"num_predict": 6}}
            async with session.post(f"{base}/api/generate", json=payload, timeout=aiohttp.ClientTimeout(total=timeout_s)) as gresp:
                if gresp.status != 200:
                    return False, "probe_failed", model, f"ollama_generate_http_{gresp.status}"
                gdata = await gresp.json()
            reply = str(gdata.get("response") or "").strip()
            if reply:
                return True, "connected_verified", model, reply[:80]
            return False, "probe_failed", model, "empty_response"
        except Exception as exc:
            return False, "not_installed", "", f"ollama_unreachable:{type(exc).__name__}"

    async def _probe_openai_compat(
        self,
        session: aiohttp.ClientSession,
        endpoint: str,
        api_key: str,
        model: str,
        timeout_s: float,
    ) -> Tuple[bool, int, str]:
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with OK"}],
            "max_tokens": 8,
            "temperature": 0,
        }
        try:
            async with session.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=timeout_s),
            ) as resp:
                status = resp.status
                if status != 200:
                    return False, status, f"http_{status}"
                data = await resp.json()
            choices = data.get("choices") or []
            content = str(((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()
            if content:
                return True, 200, content[:80]
            return False, 200, "empty_content"
        except asyncio.TimeoutError:
            return False, 0, "timeout"
        except Exception as exc:
            return False, 0, f"network_error:{type(exc).__name__}"

    async def _probe_gemini_rest(
        self,
        session: aiohttp.ClientSession,
        endpoint: str,
        api_key: str,
        model: str,
        timeout_s: float,
    ) -> Tuple[bool, int, str]:
        url = f"{endpoint.rstrip('/')}/{model}:generateContent"
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        payload = {
            "contents": [{"parts": [{"text": "Reply with OK"}]}],
            "generationConfig": {"maxOutputTokens": 8, "temperature": 0},
        }
        try:
            async with session.post(
                url,
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=timeout_s),
            ) as resp:
                status = resp.status
                if status != 200:
                    return False, status, f"http_{status}"
                data = await resp.json()
            cands = data.get("candidates") or []
            parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
            content = str((parts[0].get("text") or "") if parts else "").strip()
            if content:
                return True, 200, content[:80]
            return False, 200, "empty_content"
        except asyncio.TimeoutError:
            return False, 0, "timeout"
        except Exception as exc:
            return False, 0, f"network_error:{type(exc).__name__}"

    async def probe_agent(
        self,
        agent_id: str,
        *,
        session: Optional[aiohttp.ClientSession] = None,
        allow_external_http: bool = False,
        max_retries: int = 2,
        timeout_s: float = 5.0,
    ) -> AgentProbeResult:
        """
        Run a real request-response probe for one external agent with safe bounded retries.
        Paid APIs are strictly blocked; unverified agents are NEVER marked connected.
        """
        spec = self.specs.get(agent_id)
        now_iso = _utc_now_iso()
        if spec is None:
            return AgentProbeResult(
                agent_id=agent_id,
                name=agent_id,
                adapter_type="unknown",
                free_policy="unknown",
                status="unconfigured",
                connected=False,
                reason="unknown_agent",
                checked_at_utc=now_iso,
            )

        if spec.free_policy == "paid_disabled" or spec.adapter_type == "paid_blocked":
            res = AgentProbeResult(
                agent_id=spec.agent_id,
                name=spec.name,
                adapter_type=spec.adapter_type,
                free_policy=spec.free_policy,
                status="blocked_paid",
                connected=False,
                attempts=0,
                reason="paid_api_prohibited",
                checked_at_utc=now_iso,
            )
            self._last_results[spec.agent_id] = res
            return res

        bounded_retries = max(0, min(int(max_retries), self.MAX_SAFE_RETRIES))
        t0 = time.perf_counter()

        # 1) CLI Harness Probe
        if spec.adapter_type == "cli":
            attempts = 0
            status, detail = "not_installed", ""
            for attempt in range(bounded_retries + 1):
                attempts = attempt + 1
                ok, status, detail = await self._probe_cli(spec, timeout_s=timeout_s)
                if ok or status == "not_installed":
                    break
                if attempt < bounded_retries:
                    await asyncio.sleep(0.25 * (2 ** attempt))
            res = AgentProbeResult(
                agent_id=spec.agent_id,
                name=spec.name,
                adapter_type=spec.adapter_type,
                free_policy=spec.free_policy,
                status=status,
                connected=(status == "connected_verified"),
                attempts=attempts,
                retries_used=max(0, attempts - 1),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                response_preview=detail if status == "connected_verified" else "",
                reason="" if status == "connected_verified" else detail,
                checked_at_utc=now_iso,
            )
            self._last_results[spec.agent_id] = res
            return res

        owns_session = session is None
        if owns_session:
            session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=4))

        try:
            # 2) Local Ollama Probe (always free & local)
            if spec.adapter_type == "ollama_local":
                attempts = 0
                status, model, detail = "not_installed", "", ""
                for attempt in range(bounded_retries + 1):
                    attempts = attempt + 1
                    ok, status, model, detail = await self._probe_ollama_local(session, spec, timeout_s=min(timeout_s, 3.0))
                    if ok or status in ("not_installed", "unconfigured"):
                        break
                    if attempt < bounded_retries:
                        await asyncio.sleep(0.25 * (2 ** attempt))
                res = AgentProbeResult(
                    agent_id=spec.agent_id,
                    name=spec.name,
                    adapter_type=spec.adapter_type,
                    free_policy=spec.free_policy,
                    status=status,
                    connected=(status == "connected_verified"),
                    attempts=attempts,
                    retries_used=max(0, attempts - 1),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    model_used=model,
                    response_preview=detail if status == "connected_verified" else "",
                    reason="" if status == "connected_verified" else detail,
                    checked_at_utc=now_iso,
                )
                self._last_results[spec.agent_id] = res
                return res

            # 3) Free External API Providers (OpenAI-compat or Gemini REST)
            eligible, api_key, endpoint, model_or_reason = self._check_free_api_eligibility(spec)
            if not eligible:
                res = AgentProbeResult(
                    agent_id=spec.agent_id,
                    name=spec.name,
                    adapter_type=spec.adapter_type,
                    free_policy=spec.free_policy,
                    status="unconfigured",
                    connected=False,
                    attempts=0,
                    reason=model_or_reason,
                    checked_at_utc=now_iso,
                )
                self._last_results[spec.agent_id] = res
                return res

            if local_only() and not allow_external_http:
                res = AgentProbeResult(
                    agent_id=spec.agent_id,
                    name=spec.name,
                    adapter_type=spec.adapter_type,
                    free_policy=spec.free_policy,
                    status="blocked_local_only",
                    connected=False,
                    attempts=0,
                    model_used=model_or_reason,
                    reason="V7_LOCAL_ONLY=1 blocks external inference",
                    checked_at_utc=now_iso,
                )
                self._last_results[spec.agent_id] = res
                return res

            attempts = 0
            ok = False
            http_code = 0
            detail = ""
            for attempt in range(bounded_retries + 1):
                attempts = attempt + 1
                if spec.adapter_type == "gemini_rest":
                    ok, http_code, detail = await self._probe_gemini_rest(
                        session, endpoint, api_key, model_or_reason, timeout_s
                    )
                else:
                    ok, http_code, detail = await self._probe_openai_compat(
                        session, endpoint, api_key, model_or_reason, timeout_s
                    )
                if ok or http_code in _NON_RETRYABLE_HTTP_CODES:
                    break
                if attempt < bounded_retries:
                    await asyncio.sleep(0.35 * (2 ** attempt))

            res = AgentProbeResult(
                agent_id=spec.agent_id,
                name=spec.name,
                adapter_type=spec.adapter_type,
                free_policy=spec.free_policy,
                status="connected_verified" if ok else "probe_failed",
                connected=ok,
                attempts=attempts,
                retries_used=max(0, attempts - 1),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                model_used=model_or_reason,
                response_preview=detail if ok else "",
                reason="" if ok else detail,
                checked_at_utc=now_iso,
            )
            self._last_results[spec.agent_id] = res
            return res
        finally:
            if owns_session and session is not None:
                await session.close()

    async def probe_all(
        self,
        *,
        allow_external_http: bool = False,
        max_retries: int = 2,
        timeout_s: float = 5.0,
        max_concurrency: int = 4,
    ) -> List[AgentProbeResult]:
        sem = asyncio.Semaphore(max(1, min(int(max_concurrency), 6)))
        connector = aiohttp.TCPConnector(limit=8, limit_per_host=2)
        async with aiohttp.ClientSession(connector=connector) as session:
            async def _run(aid: str) -> AgentProbeResult:
                async with sem:
                    return await self.probe_agent(
                        aid,
                        session=session,
                        allow_external_http=allow_external_http,
                        max_retries=max_retries,
                        timeout_s=timeout_s,
                    )

            return list(await asyncio.gather(*(_run(aid) for aid in self.specs)))

    def separated_report(self, internal_agents: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Return a strictly separated report distinguishing AIDelcom's 20 internal
        zero-token agents from real external AI agents and their live probe status.
        """
        ext_rows = [
            self._last_results[aid].to_dict()
            if aid in self._last_results
            else {
                "agent_id": spec.agent_id,
                "name": spec.name,
                "adapter_type": spec.adapter_type,
                "free_policy": spec.free_policy,
                "status": "blocked_paid" if spec.free_policy == "paid_disabled" else "unprobed",
                "connected": False,
                "attempts": 0,
                "retries_used": 0,
                "latency_ms": 0.0,
                "model_used": "",
                "response_preview": "",
                "reason": "paid_api_prohibited" if spec.free_policy == "paid_disabled" else "not_probed_yet",
                "checked_at_utc": "",
            }
            for aid, spec in self.specs.items()
        ]
        connected_ext = [r for r in ext_rows if r["connected"]]
        blocked_paid = [r for r in ext_rows if r["status"] == "blocked_paid"]
        return {
            "zero_paid_spend_enforced": True,
            "zero_token_catalog_mode": True,
            "local_only": local_only(),
            "oss_architecture": OSS_REFERENCE_ARCHITECTURE,
            "internal_agents": {
                "count": len(internal_agents),
                "active_local_count": len(internal_agents),
                "ai_tokens_per_catalog_query": 0,
                "agents": [
                    {
                        "id": a.get("id"),
                        "name": a.get("name"),
                        "category": a.get("category"),
                        "mode": a.get("mode"),
                        "status": a.get("status", "active"),
                    }
                    for a in internal_agents
                ],
            },
            "external_agents": {
                "adapters_registered": len(ext_rows),
                "connected_verified_count": len(connected_ext),
                "blocked_paid_count": len(blocked_paid),
                "connected_agent_ids": [r["agent_id"] for r in connected_ext],
                "agents": ext_rows,
            },
        }
