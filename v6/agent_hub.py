"""
AIDelcom — 20-Agent Multi-Agent Hub, MCP (Model Context Protocol) Server & A2A Card.

Connects 20 specialized, production-ready AI agents directly to AIDelcom's live
catalog, V6 Smart Sales Pro engines, V7 Smart Model Router, and Google Antigravity
SDK, and exposes them via open GitHub AI-agent interoperability standards:
  - MCP JSON-RPC 2.0 (`POST /mcp`: initialize, ping, tools/list, tools/call)
    compatible with n8n, Dify, Open WebUI, LangChain, CrewAI, AutoGPT,
    Hermes Agent, Claude Code, Cursor, and Google Antigravity.
  - A2A Agent Discovery Card (`GET /.well-known/agent.json`)
  - REST Multi-Agent API (`GET /api/v1/agents`, `POST /api/v1/agents/dispatch`,
    `POST /api/v1/agents/{agent_id}/run`)
  - Telegram Saved Messages status command (`.agents`)

Strict Guarantees:
  - All 20 agents run safely in local zero-token mode by default (`V7_LOCAL_ONLY=1`).
  - Customer-facing outputs NEVER leak supplier names, warehouse names, cost prices,
    or private customer phone numbers.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from antigravity_agent import AntigravityPriceAgent, sanitize_agent_reply
from catalog import CatalogStore, extract_quantity, parse_component_line, strip_supplier_artifacts
from miniapp_db import check_build_compatibility, classify_product, extract_specs
from v6.external_agents import ExternalAgentHub, OSS_REFERENCE_ARCHITECTURE
from v6.smart_document import extract_hardware_candidate_lines, extract_model_codes_from_text
from v6.smart_memory import DISCOUNT_ASK_RE
from v6.zero_token import fix_hardware_typos

logger = logging.getLogger("aidelcom-agent-hub")

MCP_PROTOCOL_VERSION = "2024-11-05"

GITHUB_AGENT_ECOSYSTEM: List[Dict[str, str]] = [
    {"name": "Model Context Protocol (MCP)", "protocol": "JSON-RPC 2.0", "endpoint": "/mcp", "repos": "Claude Code, Cursor, Antigravity, GitHub Copilot"},
    {"name": "Omnigent Meta-Harness", "protocol": "CLI / MCP Adapter", "endpoint": "/api/v1/agents/external", "repos": "omnigent-ai/omnigent"},
    {"name": "CrewAI Multi-Agent Roles", "protocol": "MCP / REST", "endpoint": "/api/v1/agents/dispatch", "repos": "crewAIInc/crewAI"},
    {"name": "LiteLLM Free-Only Gateway", "protocol": "OpenAI-Compat Free", "endpoint": "/api/v1/agents/external", "repos": "BerriAI/litellm"},
    {"name": "Agent Orchestrator Fleet", "protocol": "Probe / Lifecycle", "endpoint": "/api/v1/agents/external/probe", "repos": "OrchestratorInc/agent-orchestrator"},
    {"name": "n8n AI Agent Workflows", "protocol": "MCP / HTTP Tool", "endpoint": "/mcp", "repos": "n8n-io/n8n"},
    {"name": "Dify Agentic Workflows", "protocol": "OpenAPI 3.1 / MCP", "endpoint": "/openapi.json", "repos": "langgenius/dify"},
    {"name": "Open WebUI Tools", "protocol": "OpenAPI 3.1 / MCP", "endpoint": "/openapi.json", "repos": "open-webui/open-webui"},
    {"name": "LangChain / LangGraph", "protocol": "MCP / REST", "endpoint": "/api/v1/agents/dispatch", "repos": "langchain-ai/langchain"},
    {"name": "AutoGPT & Hermes Agent", "protocol": "MCP / A2A", "endpoint": "/.well-known/agent.json", "repos": "Significant-Gravitas/AutoGPT, NousResearch/hermes-agent"},
    {"name": "Google Antigravity SDK", "protocol": "Native Python SDK", "endpoint": "/api/v1/agents/antigravity_consultant/run", "repos": "google-antigravity"},
]


@dataclass(frozen=True)
class AgentSpec:
    agent_id: str
    name: str
    category: str
    description: str
    mode: str  # local_zero_token | hybrid_sdk
    input_schema: Dict[str, Any]
    public_safe: bool = True


def _safe_bounded_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(val)
    except (TypeError, ValueError):
        num = default
    return max(lo, min(num, hi))


def _trim_arg(val: Any, max_chars: int = 1200) -> str:
    return str(val or "").strip()[:max_chars]


def _strip_recursive(obj: Any) -> Any:
    """Recursively sanitize strings in public agent outputs against supplier leaks."""
    if isinstance(obj, str):
        return sanitize_agent_reply(obj)
    if isinstance(obj, list):
        return [_strip_recursive(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _strip_recursive(v) for k, v in obj.items()}
    return obj


class AIDelcomAgentHub:
    """Registry, orchestrator, and MCP/A2A adapter for 20 internal zero-token agents + unified external AI hub."""

    def __init__(
        self,
        store: CatalogStore,
        v6_engine: Any = None,
        ai_router: Any = None,
        antigravity_agent: Optional[AntigravityPriceAgent] = None,
        public_base_url: str = "",
        external_hub: Optional[ExternalAgentHub] = None,
    ) -> None:
        self.store = store
        self.v6 = v6_engine
        self.ai_router = ai_router
        self.antigravity_agent = antigravity_agent or AntigravityPriceAgent.from_env(store=store)
        self.public_base_url = public_base_url.rstrip("/")
        self.external_hub = external_hub or ExternalAgentHub()
        self.omnigent: Any = None
        self._stats: Dict[str, Dict[str, Any]] = {}
        self.agents: Dict[str, AgentSpec] = {}
        self._handlers: Dict[str, Callable[[Dict[str, Any], str, bool], Awaitable[Dict[str, Any]]]] = {}
        self._register_all_20_agents()

    def _register(
        self,
        spec: AgentSpec,
        handler: Callable[[Dict[str, Any], str, bool], Awaitable[Dict[str, Any]]],
    ) -> None:
        self.agents[spec.agent_id] = spec
        self._handlers[spec.agent_id] = handler
        self._stats[spec.agent_id] = {"calls": 0, "errors": 0, "last_latency_ms": 0.0}

    def _register_all_20_agents(self) -> None:
        q_schema = {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Customer query or hardware model"},
                "limit": {"type": "integer", "default": 5, "minimum": 1, "maximum": 10},
            },
            "required": ["query"],
        }
        text_schema = {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Input message or specification text"},
            },
            "required": ["text"],
        }

        # 1. Price Lookup Agent
        async def _price_lookup(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            q = _trim_arg(args.get("query") or args.get("text"), 300)
            limit = _safe_bounded_int(args.get("limit"), 5, 1, 10)
            items = self.store.search_public(q, limit=limit)
            return {
                "ok": True,
                "query": q,
                "count": len(items),
                "currency": self.store.currency_display,
                "items": items,
            }

        self._register(
            AgentSpec(
                agent_id="price_lookup",
                name="Narx Qidiruv Agenti",
                category="catalog",
                description="Kompyuter qismlari va periferiya bo'yicha jonli katalogdan aniq sotuv narxlarini topadi.",
                mode="local_zero_token",
                input_schema=q_schema,
            ),
            _price_lookup,
        )

        # 2. Typo Fixer & Fuzzy Rescue Agent
        async def _typo_fixer(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            raw = _trim_arg(args.get("query") or args.get("text"), 300)
            limit = _safe_bounded_int(args.get("limit"), 5, 1, 10)
            fixed = fix_hardware_typos(raw)
            hits_out = []
            if self.v6 is not None:
                hits = self.v6.zero_token.fuzzy_search(fixed, limit=limit)
                for p in hits:
                    sell_uzs = self.store.compute_sell_uzs(p) if hasattr(self.store, "compute_sell_uzs") else 0
                    hits_out.append({"sku": p.sku, "name": strip_supplier_artifacts(p.name), "price_uzs": sell_uzs})
            else:
                hits_out = self.store.search_public(fixed, limit=limit)
            return {"ok": True, "original": raw, "normalized": fixed, "count": len(hits_out), "matches": hits_out}

        self._register(
            AgentSpec(
                agent_id="typo_fixer",
                name="Imlo va Sinonim Agenti",
                category="catalog",
                description="O'zbek, rus va ingliz tillaridagi xatoli yozilgan model nomlarini tuzatadi va RapidFuzz orqali topadi.",
                mode="local_zero_token",
                input_schema=q_schema,
            ),
            _typo_fixer,
        )

        # 3. PC Builder Agent
        async def _pc_builder(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            text = _trim_arg(args.get("text"), 500)
            if not text and args.get("budget_usd") is not None:
                role = _trim_arg(args.get("role") or "gaming", 32)
                try:
                    b_val = float(args["budget_usd"])
                    if 100 <= b_val <= 20000:
                        text = f"{int(round(b_val))}$ ga {role} kompyuter yig'ib ber"
                except (TypeError, ValueError):
                    return {"ok": False, "error": "invalid_budget_usd"}
            res = self.store.handle_query(text, include_admin=False, session_id=sid or None, record_profit=False)
            return {
                "ok": True,
                "should_reply": bool(res.get("should_reply")),
                "is_budget_build": bool(res.get("is_budget_build")),
                "total_sell_uzs": res.get("total_sell_uzs"),
                "reply": str(res.get("reply") or ""),
            }

        self._register(
            AgentSpec(
                agent_id="pc_builder",
                name="Kompyuter Yig'uvchi Agenti",
                category="hardware",
                description="$500-$5000 budjet va vazifa (gaming, render, ofis, dizayn) bo'yicha mos PC konfiguratsiya yig'adi.",
                mode="local_zero_token",
                input_schema={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Masalan: '800$ ga gaming kompyuter yigib ber'"},
                        "budget_usd": {"type": "number", "minimum": 300, "maximum": 10000},
                        "role": {"type": "string", "enum": ["gaming", "office", "design", "render", "universal"]},
                    },
                },
            ),
            _pc_builder,
        )

        # 4. Compatibility Guard Agent
        async def _compatibility_guard(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            parts_in = args.get("parts") or {}
            if not isinstance(parts_in, dict) and args.get("text"):
                parts_in = {}
                for line in str(args["text"]).splitlines():
                    line_s = line.strip()
                    if not line_s:
                        continue
                    cat = classify_product(line_s)
                    if cat in ("cpu", "mb", "ram", "gpu", "psu", "cooler", "case", "ssd"):
                        parts_in[cat] = line_s
            prepared: Dict[str, Any] = {}
            for slot, val in parts_in.items():
                name = val.get("name") if isinstance(val, dict) else str(val)
                cat = slot if slot in ("cpu", "mb", "ram", "gpu", "psu", "cooler", "case", "ssd") else classify_product(name)
                prepared[cat] = {"name": name, "specs": extract_specs(name, cat)}
            compat = check_build_compatibility(prepared)
            return {"ok": True, "slots_checked": sorted(prepared.keys()), **compat}

        self._register(
            AgentSpec(
                agent_id="compatibility_guard",
                name="Moslik Tekshiruvchi Agenti",
                category="hardware",
                description="CPU/MB soket (LGA1700, AM5), DDR4/DDR5 RAM va PSU quvvat mosligini tekshiradi.",
                mode="local_zero_token",
                input_schema={
                    "type": "object",
                    "properties": {
                        "parts": {"type": "object", "description": "Dict of slot -> product name (cpu, mb, ram, gpu, psu)"},
                        "text": {"type": "string", "description": "Multi-line list of PC parts"},
                    },
                },
            ),
            _compatibility_guard,
        )

        # 5. Technical Analog Finder Agent
        async def _analog_finder(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            q = _trim_arg(args.get("query") or args.get("text"), 300)
            limit = _safe_bounded_int(args.get("limit"), 5, 1, 10)
            info = self.store.find_technical_analogs(q, limit=limit)
            cands = [
                {
                    "name": strip_supplier_artifacts(str(c.get("name") or "")),
                    "price_uzs": int(c.get("sell_uzs") or c.get("price_uzs") or 0),
                    "price_usd": float(c.get("sell_usd") or c.get("price_usd") or 0),
                }
                for c in (info.get("candidates") or [])[:limit]
            ]
            return {"ok": True, "target": q, "count": len(cands), "analogs": cands}

        self._register(
            AgentSpec(
                agent_id="analog_finder",
                name="Texnik Analog Agenti",
                category="hardware",
                description="Tugagan yoki topilmagan model o'rniga omborda mavjud eng yaqin texnik analoglarni topadi.",
                mode="local_zero_token",
                input_schema=q_schema,
            ),
            _analog_finder,
        )

        # 6. Price Comparator Agent
        async def _price_comparator(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            text = _trim_arg(args.get("text") or args.get("query"), 400)
            if not text and isinstance(args.get("items"), list):
                text = " vs ".join(_trim_arg(x, 80) for x in args["items"][:4])
            if "vs" not in text.lower() and "solishtir" not in text.lower():
                text = f"{text} solishtir"
            res = self.store.handle_query(text, include_admin=False, record_profit=False)
            return {
                "ok": True,
                "should_reply": bool(res.get("should_reply")),
                "is_compare": bool(res.get("is_compare")),
                "reply": str(res.get("reply") or ""),
            }

        self._register(
            AgentSpec(
                agent_id="price_comparator",
                name="Narx Taqqoslash Agenti",
                category="sales",
                description="2-4 ta model narxi va xususiyatlarini yonma-yon taqqoslaydi ('RTX 5060 vs RTX 4060').",
                mode="local_zero_token",
                input_schema={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "Comparison query, e.g. 'i5 12400F vs Ryzen 5 5600'"},
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                },
            ),
            _price_comparator,
        )

        # 7. Stock Verifier Agent
        async def _stock_verifier(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            q = _trim_arg(args.get("query") or args.get("text"), 300)
            qty_arg = args.get("qty")
            parsed_qty, stripped = extract_quantity(q)
            qty = _safe_bounded_int(qty_arg if qty_arg is not None else parsed_qty, 1, 1, 10000)
            if self.v6 is not None:
                _, cat_hint, _, body = parse_component_line(stripped)
                hits = self.v6.zero_token.fuzzy_search(body or q, limit=1, category_hint=cat_hint)
                if hits:
                    stk = self.v6.stock.check_stock(hits[0], requested_qty=qty)
                    return {
                        "ok": True,
                        "product": strip_supplier_artifacts(hits[0].name),
                        "requested_qty": qty,
                        "status": stk.customer_status_uz,
                        "summary": stk.customer_summary(),
                    }
            pub = self.store.search_public(stripped or q, limit=1)
            return {
                "ok": True,
                "requested_qty": qty,
                "available": bool(pub),
                "product": pub[0]["name"] if pub else "",
            }

        self._register(
            AgentSpec(
                agent_id="stock_verifier",
                name="Ostatka va Zaxira Agenti",
                category="operations",
                description="So'ralgan miqdor (masalan 5 yoki 20 dona) bo'yicha mahsulot mavjudligini tekshiradi.",
                mode="local_zero_token",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "qty": {"type": "integer", "default": 1, "minimum": 1},
                    },
                    "required": ["query"],
                },
            ),
            _stock_verifier,
        )

        # 8. Cross-Sell / Upsell Advisor Agent
        async def _upsell_advisor(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            product_name = str(args.get("query") or args.get("text") or "kompyuter").strip()
            cat_override = args.get("category")
            suggestion = ""
            if self.v6 is not None:
                suggestion = self.v6.sales.format_optional_upsell_text(
                    product_name,
                    category_override=str(cat_override) if cat_override else None,
                )
            return {"ok": True, "product": product_name, "suggestion": suggestion}

        self._register(
            AgentSpec(
                agent_id="upsell_advisor",
                name="Qo'shimcha Savdo (Cross-Sell) Agenti",
                category="sales",
                description="Tanlangan mahsulot yoki kompyuter uchun mos aksessuar va qo'shimcha jihozlarni tavsiya qiladi.",
                mode="local_zero_token",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Product name or 'kompyuter'"},
                        "category": {"type": "string"},
                    },
                },
            ),
            _upsell_advisor,
        )

        # 9. Profit & Discount Negotiator Agent
        async def _profit_negotiator(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            text = str(args.get("text") or args.get("query") or "").strip()
            tier = str(args.get("customer_tier") or "yangi")
            if self.v6 is not None and sid:
                res = self.v6._handle_discount_request(text, sid, tier)
                if res:
                    return {"ok": True, "should_reply": bool(res.get("should_reply")), "reply": str(res.get("reply") or "")}
            return {
                "ok": True,
                "should_reply": True,
                "reply": "Narxlarimiz eng qulay ulgurji darajada shakllantirilgan. Katta hajmli buyurtmalarda qo'shimcha chegirma ko'rib chiqiladi.",
            }

        self._register(
            AgentSpec(
                agent_id="profit_negotiator",
                name="Chegirma va Foyda Himoya Agenti",
                category="sales",
                description="Minimal foyda chegarasini buzmasdan mijozning chegirma so'rovlariga muloyim javob beradi.",
                mode="local_zero_token",
                input_schema=text_schema,
            ),
            _profit_negotiator,
        )

        # 10. Tender & RFP Analyst Agent
        async def _tender_analyst(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            spec_text = str(args.get("text") or args.get("query") or "").strip()
            lines = extract_hardware_candidate_lines(spec_text) or [l.strip() for l in spec_text.splitlines() if l.strip()]
            matched_items = []
            for line in lines[:12]:
                hits = self.store.search_public(line, limit=1)
                matched_items.append(
                    {
                        "requirement": line[:120],
                        "matched": bool(hits),
                        "candidate": hits[0] if hits else None,
                    }
                )
            matched_count = sum(1 for m in matched_items if m["matched"])
            return {
                "ok": True,
                "requirements_count": len(matched_items),
                "matched_count": matched_count,
                "items": matched_items,
            }

        self._register(
            AgentSpec(
                agent_id="tender_analyst",
                name="Tender va TZ Tahlil Agenti",
                category="sales",
                description="Ko'p qatorli tender / texnik topshiriq (TZ) ro'yxatini tahlil qilib har bir bandga mos jihoz topadi.",
                mode="local_zero_token",
                input_schema=text_schema,
            ),
            _tender_analyst,
        )

        # 11. Document & Spec List Reader Agent
        async def _document_reader(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            raw = str(args.get("text") or "").strip()
            lines = extract_hardware_candidate_lines(raw)
            codes = extract_model_codes_from_text(raw)
            return {
                "ok": True,
                "candidate_lines": lines[:20],
                "model_codes": codes[:20],
                "count": len(lines),
            }

        self._register(
            AgentSpec(
                agent_id="document_reader",
                name="Hujjat va Ro'yxat O'quvchi Agenti",
                category="operations",
                description="Erkin matn yoki hujjat tarkibidan kompyuter qismlari qatorlari va model kodlarini ajratib oladi.",
                mode="local_zero_token",
                input_schema=text_schema,
            ),
            _document_reader,
        )

        # 12. Voice Transcriber Agent
        async def _voice_transcriber(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            status = self.v6.voice.status() if self.v6 is not None else {"ready": False, "backends": []}
            return {
                "ok": True,
                "voice_status": status,
                "endpoint": "/api/v1/voice",
                "supported_formats": ["ogg", "opus", "mp3", "wav", "m4a"],
            }

        self._register(
            AgentSpec(
                agent_id="voice_transcriber",
                name="Ovozli So'rov (STT) Agenti",
                category="operations",
                description="Telegram ovozli xabarlarini matnga o'girish (Groq Whisper / lokal faster-whisper) holatini boshqaradi.",
                mode="local_zero_token",
                input_schema={"type": "object", "properties": {}},
            ),
            _voice_transcriber,
        )

        # 13. Session Memory Agent
        async def _session_memory(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            target_sid = str(args.get("session_id") or sid or "").strip()
            followup = str(args.get("text") or "").strip()
            if self.v6 is not None and target_sid and followup:
                res = self.v6.memory.handle_advanced_followup(self.store, target_sid, followup)
                if res:
                    return {"ok": True, "handled": True, "reply": str(res.get("reply") or "")}
            has_live = bool(target_sid and self.store.has_session(target_sid))
            has_v6 = bool(self.v6 is not None and target_sid and self.v6.memory.get_session(target_sid))
            return {"ok": True, "handled": False, "has_session": has_live or has_v6}

        self._register(
            AgentSpec(
                agent_id="session_memory",
                name="Suhbat Xotirasi Agenti",
                category="sales",
                description="Mijozning oldingi konfiguratsiyasini eslab qoladi va 'monitorsiz qil', 'arzonroq' kabi tahrirlarni bajaradi.",
                mode="local_zero_token",
                input_schema={
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string"},
                        "text": {"type": "string"},
                    },
                },
            ),
            _session_memory,
        )

        # 14. Demand & Shortage Tracker Agent
        async def _demand_tracker(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            q = str(args.get("query") or args.get("text") or "").strip()
            recorded = False
            if self.v6 is not None and q:
                self.v6.demand.record_missing_product(query=q, telegram_id=sid or "agent_api", customer_name="", notify_consent=False)
                recorded = True
            return {
                "ok": True,
                "recorded": recorded,
                "query": q,
                "message": "So'rov talablar ro'yxatiga qayd etildi." if recorded else "Talab monitoringi faol.",
            }

        self._register(
            AgentSpec(
                agent_id="demand_tracker",
                name="Talab va Defitsit Agenti",
                category="operations",
                description="Bazada vaqtincha topilmagan mahsulot so'rovlarini qayd etib, qayta kelganda ogohlantirish tayyorlaydi.",
                mode="local_zero_token",
                input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
            ),
            _demand_tracker,
        )

        # 15. Price Change Watcher Agent
        async def _price_watcher(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            counts = self.store.counts()
            out: Dict[str, Any] = {
                "ok": True,
                "total_products": counts.get("total", 0),
                "usd_rate": self.store.usd_rate,
                "currency_display": self.store.currency_display,
            }
            if include_admin and self.v6 is not None:
                out["monitor"] = self.v6.price_monitor.get_monitor_dashboard(limit=10)
            return out

        self._register(
            AgentSpec(
                agent_id="price_watcher",
                name="Narx O'zgarishlari Monitori Agenti",
                category="operations",
                description="Katalog hajmi, valyuta kursi va narx o'zgarishlari holatini kuzatadi.",
                mode="local_zero_token",
                input_schema={"type": "object", "properties": {}},
            ),
            _price_watcher,
        )

        # 16. Mini CRM Profiler Agent
        async def _crm_profiler(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            if not include_admin:
                return {"ok": True, "crm_active": self.v6 is not None, "scope": "public_summary_only"}
            customers = self.v6.crm.list_customers(limit=10) if self.v6 is not None else []
            return {"ok": True, "crm_active": self.v6 is not None, "recent_customers_count": len(customers)}

        self._register(
            AgentSpec(
                agent_id="crm_profiler",
                name="Mijozlar (Mini CRM) Agenti",
                category="operations",
                description="Mijoz toifalari (yangi/doimiy/VIP) va buyurtma holatini boshqaradi (PII himoyalangan).",
                mode="local_zero_token",
                input_schema={"type": "object", "properties": {}},
                public_safe=True,
            ),
            _crm_profiler,
        )

        # 17. Commercial Proposal Exporter Agent
        async def _proposal_exporter(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            target_sid = str(args.get("session_id") or sid or "").strip()
            rows = self.store.get_session_export_rows(target_sid) if target_sid else []
            return {
                "ok": True,
                "rows_ready": len(rows),
                "export_endpoints": ["/api/v1/export/excel", "/api/v1/export/pdf"],
                "preview": rows[:5],
            }

        self._register(
            AgentSpec(
                agent_id="proposal_exporter",
                name="Tijorat Taklifi (Excel/PDF) Agenti",
                category="sales",
                description="Sessiyadagi kompyuter konfiguratsiyasini Excel (.xlsx) va PDF tijorat taklifiga tayyorlaydi.",
                mode="local_zero_token",
                input_schema={"type": "object", "properties": {"session_id": {"type": "string"}}},
            ),
            _proposal_exporter,
        )

        # 18. Hardware Specs Extractor Agent
        async def _specs_extractor(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            name = str(args.get("query") or args.get("text") or "").strip()
            cat = classify_product(name)
            specs = extract_specs(name, cat)
            return {"ok": True, "product": name, "category": cat, "specs": specs}

        self._register(
            AgentSpec(
                agent_id="specs_extractor",
                name="Texnik Xususiyatlar Agenti",
                category="hardware",
                description="Mahsulot nomidan kategoriya, soket, DDR turi, hajm, chastota va VRAM kabi parametrlarni ajratadi.",
                mode="local_zero_token",
                input_schema=q_schema,
            ),
            _specs_extractor,
        )

        # 19. Google Antigravity SDK AI Consultant Agent
        async def _antigravity_consultant(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            text = str(args.get("text") or args.get("query") or "").strip()
            if self.antigravity_agent.is_available():
                return await self.antigravity_agent.answer_query(text, session_id=sid or None, store=self.store)
            # Graceful deterministic fallback using local CatalogStore when SDK/key is inactive
            det = self.store.handle_query(text, include_admin=False, session_id=sid or None, record_profit=False)
            return {
                "ok": True,
                "sdk_status": self.antigravity_agent.status(),
                "fallback_used": "local_catalog",
                "should_reply": bool(det.get("should_reply")),
                "reply": str(det.get("reply") or ""),
            }

        self._register(
            AgentSpec(
                agent_id="antigravity_consultant",
                name="Google Antigravity SDK AI Agenti",
                category="ai_platform",
                description="Murakkab tabiiy tildagi savollarni Google Antigravity SDK (yoki xavfsiz lokal fallback) orqali yechadi.",
                mode="hybrid_sdk",
                input_schema=text_schema,
            ),
            _antigravity_consultant,
        )

        # 20. System Guardian & 20-Provider V7 Switch Agent
        async def _system_guardian(args: Dict[str, Any], sid: str, include_admin: bool) -> Dict[str, Any]:
            switch_info = self.ai_router.switch_status() if self.ai_router is not None else {}
            registry = switch_info.get("provider_registry") or {}
            providers_total = len(registry)
            guard = getattr(self.ai_router, "guard", None) if self.ai_router is not None else None
            free_limits = guard.status_summary() if guard is not None else {}
            paid_disabled = [
                name for name, info in registry.items()
                if isinstance(info, dict) and info.get("policy") == "paid_disabled"
            ]
            from v6.memory_optimizer import get_ram_snapshot

            sep = self.separated_agent_report()
            return {
                "ok": True,
                "agents_connected": len(self.agents),
                "internal_agents_active": sep["internal_agents"]["active_local_count"],
                "external_agents_registered": sep["external_agents"]["adapters_registered"],
                "external_agents_connected_verified": sep["external_agents"]["connected_verified_count"],
                "paid_tier_forbidden": True,
                "omnigent_attached": self.omnigent is not None,
                "ram": get_ram_snapshot(),
                "external_paid_blocked": sep["external_agents"]["blocked_paid_count"],
                "catalog_products": self.store.counts().get("total", 0),
                "v7_external_providers_catalog": providers_total,
                "local_only": bool((switch_info.get("checks") or {}).get("local_only", True)),
                "paid_providers_disabled": len(paid_disabled),
                "free_limits": free_limits,
                "antigravity_sdk": self.antigravity_agent.status(),
                "mcp_endpoint": f"{self.public_base_url}/mcp" if self.public_base_url else "/mcp",
            }

        self._register(
            AgentSpec(
                agent_id="system_guardian",
                name="Tizim Sog'lig'i va Xavfsizlik Agenti",
                category="ai_platform",
                description="20 ta ulangan agent, V7 AI Switch, kesh va xavfsizlik cheklovlari diagnostikasini tekshiradi.",
                mode="local_zero_token",
                input_schema={"type": "object", "properties": {}},
            ),
            _system_guardian,
        )

    def list_agents(self) -> List[Dict[str, Any]]:
        out = []
        for aid, spec in self.agents.items():
            st = self._stats.get(aid, {})
            out.append(
                {
                    "id": spec.agent_id,
                    "mcp_tool_name": f"aidelcom_{spec.agent_id}",
                    "name": spec.name,
                    "category": spec.category,
                    "description": spec.description,
                    "mode": spec.mode,
                    "status": "active",
                    "calls": st.get("calls", 0),
                    "last_latency_ms": st.get("last_latency_ms", 0.0),
                    "input_schema": spec.input_schema,
                }
            )
        return out

    def separated_agent_report(self) -> Dict[str, Any]:
        """Strictly separate the 20 internal zero-token agents from real external AI agents."""
        return self.external_hub.separated_report(self.list_agents())

    async def probe_external_agents(
        self,
        *,
        allow_external_http: bool = False,
        max_retries: int = 2,
        timeout_s: float = 5.0,
    ) -> Dict[str, Any]:
        """Run bounded live request-response probes across external AI agents ($0.00 policy)."""
        await self.external_hub.probe_all(
            allow_external_http=allow_external_http,
            max_retries=max_retries,
            timeout_s=timeout_s,
        )
        return self.separated_agent_report()

    def summary(self) -> Dict[str, Any]:
        sep = self.separated_agent_report()
        return {
            "total_agents": len(self.agents),
            "active_agents": len(self.agents),
            "internal_agents_count": sep["internal_agents"]["count"],
            "external_agents_registered": sep["external_agents"]["adapters_registered"],
            "external_agents_connected_verified": sep["external_agents"]["connected_verified_count"],
            "external_paid_blocked": sep["external_agents"]["blocked_paid_count"],
            "oss_architecture": OSS_REFERENCE_ARCHITECTURE,
            "protocols": ["MCP (JSON-RPC 2.0)", "A2A (/.well-known/agent.json)", "OpenAPI 3.1", "Telegram"],
            "mcp_endpoint": "/mcp",
            "agent_card_endpoint": "/.well-known/agent.json",
            "external_agents_endpoint": "/api/v1/agents/external",
            "agent_ids": list(self.agents.keys()),
        }

    async def run_agent(
        self,
        agent_id: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        session_id: str = "",
        include_admin: bool = False,
    ) -> Dict[str, Any]:
        aid = str(agent_id or "").strip().lower()
        if aid.startswith("aidelcom_"):
            aid = aid[len("aidelcom_"):]
        handler = self._handlers.get(aid)
        if handler is None:
            return {"ok": False, "error": f"Unknown agent_id: {agent_id}", "available_agents": list(self.agents.keys())}

        t0 = time.perf_counter()
        try:
            res = await handler(dict(args or {}), session_id, include_admin)
            lat = round((time.perf_counter() - t0) * 1000.0, 2)
            self._stats[aid]["calls"] += 1
            self._stats[aid]["last_latency_ms"] = lat
            safe_res = res if include_admin else _strip_recursive(res)
            return {"agent_id": aid, "latency_ms": lat, **safe_res}
        except Exception as exc:
            self._stats[aid]["errors"] += 1
            logger.warning("Agent %s error: %s", aid, type(exc).__name__)
            return {"ok": False, "agent_id": aid, "error": "agent_execution_failed"}

    def pick_agent_for_text(self, text: str) -> str:
        """Select the best specialist agent among the 20 connected agents for a customer message."""
        s = str(text or "").strip()
        low = s.lower()
        if not s:
            return "system_guardian"
        if DISCOUNT_ASK_RE.search(s):
            return "profit_negotiator"
        if re.search(r"(\btender\b|\bтз\b|texnik\s+topshiriq|spetsifikatsiy)", low):
            return "tender_analyst"
        if re.search(r"(mos\s*kel|compatible|совместим|soket\s+mos)", low):
            return "compatibility_guard"
        if re.search(r"(\bvs\b|solishtir|taqqosla|сравни)", low):
            return "price_comparator"
        if re.search(r"(\banalog|аналог|o['’`]?rniga|orniga|o['’`]?xshash)", low):
            return "analog_finder"
        if re.search(r"(kompyuter\s+yig|sborka|сборк|\$\s*\d{3,4}|\d{3,4}\s*\$|\d+\s*mln)", low):
            return "pc_builder"
        if re.search(r"(parametr|xususiyat|specs|характеристик)", low):
            return "specs_extractor"
        if re.search(r"(\d+\s*(?:ta|dona|шт))", low):
            return "stock_verifier"
        if len(s.splitlines()) >= 3:
            return "document_reader"
        return "price_lookup"

    async def dispatch(
        self,
        text: str,
        *,
        session_id: str = "",
        include_admin: bool = False,
    ) -> Dict[str, Any]:
        """Multi-Agent Orchestrator: routes free-text requests to the best specialist agent with typo rescue."""
        chosen = self.pick_agent_for_text(text)
        res = await self.run_agent(chosen, {"query": text, "text": text}, session_id=session_id, include_admin=include_admin)

        # Automatic handoff: if price_lookup found 0 matches, hand off to typo_fixer!
        if chosen == "price_lookup" and res.get("count", 0) == 0:
            rescued = await self.run_agent("typo_fixer", {"query": text}, session_id=session_id, include_admin=include_admin)
            if rescued.get("count", 0) > 0:
                rescued["handoff_from"] = "price_lookup"
                return rescued
        return res

    def build_a2a_agent_card(self) -> Dict[str, Any]:
        """Agent-to-Agent (A2A) discovery manifest for external GitHub AI agents & orchestrators."""
        base = self.public_base_url or "https://delcom-ai-agent-production.up.railway.app"
        return {
            "name": "AIDelcom Multi-Agent Hub",
            "version": "7.1.0",
            "description": (
                "20 ta ixtisoslashgan AI-agentdan iborat kompyuter jihozlari narx, PC yig'ish, "
                "analog va tijorat taklifi tizimi (MCP + OpenAPI + A2A mos)."
            ),
            "url": base,
            "capabilities": {
                "mcp": True,
                "openapi": True,
                "streaming": False,
                "multi_agent_dispatch": True,
            },
            "endpoints": {
                "mcp": f"{base}/mcp",
                "openapi": f"{base}/openapi.json",
                "agents_list": f"{base}/api/v1/agents",
                "agents_dispatch": f"{base}/api/v1/agents/dispatch",
            },
            "skills": [
                {
                    "id": spec.agent_id,
                    "name": spec.name,
                    "description": spec.description,
                    "category": spec.category,
                    "mode": spec.mode,
                }
                for spec in self.agents.values()
            ],
            "github_integrations": GITHUB_AGENT_ECOSYSTEM,
        }

    async def handle_mcp_jsonrpc(
        self,
        payload: Dict[str, Any],
        *,
        include_admin: bool = False,
    ) -> Dict[str, Any]:
        """Model Context Protocol (MCP) JSON-RPC 2.0 endpoint for external AI agents."""
        req_id = payload.get("id")
        method = str(payload.get("method") or "").strip()
        params = payload.get("params") or {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "aidelcom-20-agents-mcp",
                        "version": "7.1.0",
                    },
                },
            }

        if method in ("notifications/initialized", "ping"):
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            tools = [
                {
                    "name": f"aidelcom_{spec.agent_id}",
                    "description": f"[{spec.category}] {spec.name}: {spec.description}",
                    "inputSchema": spec.input_schema,
                }
                for spec in self.agents.values()
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "").strip()
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                arguments = {}
            result = await self.run_agent(tool_name, arguments, include_admin=include_admin)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "isError": not bool(result.get("ok", False)),
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def format_telegram_summary(self) -> str:
        sep = self.separated_agent_report()
        ext = sep["external_agents"]
        lines = [
            f"🤖 AIDelcom Multi-Agent Hub — {len(self.agents)} ta faol agent (ichki, 0-token lokal):\n",
        ]
        for idx, spec in enumerate(self.agents.values(), 1):
            icon = "🧠" if spec.mode == "hybrid_sdk" else "⚡"
            lines.append(f"{idx:02d}. {icon} {spec.name} (`{spec.agent_id}`)")
        lines.append(
            f"\n🌐 Tashqi AI agentlar (alohida hisob, $0.00 qoida): "
            f"{ext['connected_verified_count']}/{ext['adapters_registered']} live tasdiqlangan "
            f"(pullik API bloklangan: {ext['blocked_paid_count']})"
        )
        base = self.public_base_url or "https://delcom-ai-agent-production.up.railway.app"
        lines.append("\n🔌 GitHub / AI ulanish nuqtalari:")
        lines.append(f"• MCP Server: {base}/mcp")
        lines.append(f"• A2A Agent Card: {base}/.well-known/agent.json")
        lines.append(f"• REST Hub: {base}/api/v1/agents")
        lines.append(f"• External Agents: {base}/api/v1/agents/external")
        return "\n".join(lines)
