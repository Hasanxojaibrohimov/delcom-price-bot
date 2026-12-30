"""
AIDelcom — Google Antigravity SDK AI-Agent Integration for Price Inquiries.

Understands natural-language, typo-heavy, and mixed Uzbek/Russian/English
customer hardware questions using the Google Antigravity Python SDK (`Agent`,
`LocalAgentConfig`, custom Python tools, Pydantic structured output, and
`BudgetConfig`), while strictly enforcing AIDelcom's safety guarantees:
  - Never invents prices (prices always come from CatalogStore tools).
  - Never leaks supplier names (Delcom, Age Computers, FortPro, R23, Buzzshop).
  - Respects `V7_LOCAL_ONLY` and PII redaction rules (no emails/phones/keys sent).
  - Opt-in via `ANTIGRAVITY_AGENT_ENABLED=1` with graceful fallback when the
    `google-antigravity` package or `GEMINI_API_KEY` is not installed/configured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import asyncio
import json
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional

from catalog import CatalogStore, format_int, round_to_thousand, strip_supplier_artifacts
from v6.ai_switch import local_only

logger = logging.getLogger("delcom-antigravity-agent")

# Optional Pydantic import: keeps base requirements.txt & existing CI runnable without extra deps
try:
    from pydantic import BaseModel as _PydanticBaseModel, Field as _PydanticField

    PYDANTIC_AVAILABLE = True
except ImportError:
    _PydanticBaseModel = None  # type: ignore[assignment]
    _PydanticField = None  # type: ignore[assignment]
    PYDANTIC_AVAILABLE = False

# Optional SDK import: keeps the bot and CI runnable even when google-antigravity is not installed
try:
    from google.antigravity import Agent, LocalAgentConfig, types as agy_types

    ANTIGRAVITY_SDK_AVAILABLE = True
except ImportError:
    Agent = None  # type: ignore[assignment]
    LocalAgentConfig = None  # type: ignore[assignment]
    agy_types = None  # type: ignore[assignment]
    ANTIGRAVITY_SDK_AVAILABLE = False


PII_SECRET_RE = re.compile(
    r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"
    r"|(?:\+998|\b998)[\s()-]*\d"
    r"|\b(?:sk-|gsk_|AIza)[A-Za-z0-9_-]{12,}",
    re.IGNORECASE,
)

SUPPLIER_LEAK_RE = re.compile(
    r"(https?://t\.me/\S+|@?(?:delcomuz|agecomputer)\b|"
    r"\b(?:delcom|age\s*computers?|fort\s*pro|fortpro|buzzshop|r23)\b|"
    r"(?:янгиюль|карасу|чилонзар))",
    re.IGNORECASE,
)


if PYDANTIC_AVAILABLE:
    class AgentPriceResponse(_PydanticBaseModel):
        """Structured output returned by the Antigravity Price Agent."""

        intent: str = _PydanticField(
            default="price_lookup",
            description="One of: price_lookup, comparison, analog, pc_build, clarification, chitchat",
        )
        normalized_queries: List[str] = _PydanticField(
            default_factory=list,
            description="Cleaned hardware model names extracted from the customer message",
        )
        matched_skus: List[str] = _PydanticField(
            default_factory=list,
            description="Product SKUs/models verified via search_catalog_prices tool",
        )
        needs_clarification: bool = _PydanticField(
            default=False,
            description="True if the customer's question is too vague and needs a follow-up question",
        )
        reply_text: str = _PydanticField(
            default="",
            description="Polite Uzbek customer reply using ONLY verified prices from tools and ZERO supplier names",
        )
else:
    @dataclass
    class AgentPriceResponse:  # type: ignore[no-redef]
        """Lightweight fallback schema when pydantic is not installed."""

        intent: str = "price_lookup"
        normalized_queries: List[str] = field(default_factory=list)
        matched_skus: List[str] = field(default_factory=list)
        needs_clarification: bool = False
        reply_text: str = ""

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "AgentPriceResponse":
            return cls(
                intent=str(data.get("intent") or "price_lookup"),
                normalized_queries=[str(x) for x in (data.get("normalized_queries") or []) if str(x).strip()],
                matched_skus=[str(x) for x in (data.get("matched_skus") or []) if str(x).strip()],
                needs_clarification=bool(data.get("needs_clarification", False)),
                reply_text=str(data.get("reply_text") or ""),
            )


SYSTEM_IDENTITY = (
    "You are a helpful computer hardware sales consultant for an electronics store in Uzbekistan. "
    "Understand customer questions in Uzbek (Latin/Cyrillic), Russian, or English, fix typos in hardware "
    "model names (e.g. 'ay5 12400f' -> 'i5 12400F', 'ertex 5060' -> 'RTX 5060'), and ALWAYS call "
    "`search_catalog_prices` or `check_product_analogs` before quoting any price. "
    "STRICT RULES: "
    "1) NEVER invent or estimate prices—only quote numbers returned by your tools. "
    "2) NEVER mention supplier names (Delcom, Age Computers, FortPro, R23, Buzzshop) or warehouse names. "
    "3) Reply concisely in Uzbek with clear bullet points and UZS prices. "
    "4) If the message is pure chitchat ('Salom', 'Rahmat', 'Ok'), set intent='chitchat' and reply_text=''."
)


def sanitize_agent_reply(text: str) -> str:
    """Guarantee that supplier names, links, and warehouse identifiers never reach customers."""
    cleaned = SUPPLIER_LEAK_RE.sub("", str(text or ""))
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def contains_sensitive_pii(text: str) -> bool:
    """Prevent forwarding customer contact details or API credentials to external LLMs."""
    return bool(PII_SECRET_RE.search(text or ""))


def build_catalog_tools(store: CatalogStore) -> List[Callable[..., str]]:
    """Build customer-safe Python tool functions bound to a live CatalogStore instance."""

    def search_catalog_prices(query: str, limit: int = 5) -> str:
        """Search the live hardware catalog for matching products and their final customer prices.

        Args:
            query: Hardware model name or product query (e.g. "i5 12400F", "RTX 5060", "TP-Link AX73").
            limit: Maximum number of matching products to return (1 to 10).
        """
        safe_limit = max(1, min(int(limit or 5), 10))
        items = store.search_public(str(query or "").strip(), limit=safe_limit)
        safe_items = []
        for item in items:
            safe_items.append(
                {
                    "sku": str(item.get("sku") or item.get("model") or ""),
                    "name": strip_supplier_artifacts(str(item.get("name") or "")),
                    "price_uzs": int(item.get("sell_uzs") or item.get("price_uzs") or 0),
                    "price_usd": float(item.get("sell_usd") or item.get("price_usd") or 0),
                    "in_stock": bool(item.get("in_stock", True)),
                }
            )
        return json.dumps(
            {
                "query": query,
                "count": len(safe_items),
                "currency_display": store.currency_display,
                "items": safe_items,
            },
            ensure_ascii=False,
        )

    def calculate_markup_price(base_price: float, currency: str = "USD") -> str:
        """Calculate the final customer selling price with current store markup and exchange rate.

        Args:
            base_price: Base unit price (must be > 0).
            currency: Base currency code, either "USD" or "UZS".
        """
        price = float(base_price or 0.0)
        if price <= 0:
            return json.dumps({"ok": False, "error": "base_price must be positive"})

        cur = str(currency or "USD").strip().upper()
        usd_rate = store.usd_rate if store.usd_rate > 1000 else 12900.0
        if store.markup_mode == "fixed":
            if cur == "UZS":
                sell_uzs = round_to_thousand(price + store.markup_fixed_usd * usd_rate)
                sell_usd = round(sell_uzs / usd_rate, 2)
            else:
                sell_usd = round(price + store.markup_fixed_usd, 2)
                sell_uzs = round_to_thousand(sell_usd * usd_rate)
        else:
            mult = 1.0 + (max(0.0, store.markup_percent) / 100.0)
            if cur == "UZS":
                sell_uzs = round_to_thousand(price * mult)
                sell_usd = round(sell_uzs / usd_rate, 2)
            else:
                sell_usd = round(price * mult, 2)
                sell_uzs = round_to_thousand(sell_usd * usd_rate)

        return json.dumps(
            {
                "ok": True,
                "sell_usd": sell_usd,
                "sell_uzs": sell_uzs,
                "formatted_uzs": f"{format_int(sell_uzs)} so'm",
            },
            ensure_ascii=False,
        )

    def check_product_analogs(product_query: str, limit: int = 3) -> str:
        """Find in-stock technical analogs when a requested hardware model is unavailable.

        Args:
            product_query: Unavailable product name or model (e.g. "RTX 4060", "TL-WR840N").
            limit: Maximum number of analog candidates to return (1 to 5).
        """
        safe_limit = max(1, min(int(limit or 3), 5))
        analog_res = store.find_technical_analogs(str(product_query or "").strip(), limit=safe_limit)
        analogs = []
        for cand in (analog_res.get("candidates") or [])[:safe_limit]:
            analogs.append(
                {
                    "name": strip_supplier_artifacts(str(cand.get("name") or "")),
                    "price_uzs": int(cand.get("sell_uzs") or cand.get("price_uzs") or 0),
                    "price_usd": float(cand.get("sell_usd") or cand.get("price_usd") or 0),
                }
            )
        return json.dumps(
            {"target": product_query, "count": len(analogs), "analogs": analogs},
            ensure_ascii=False,
        )

    return [search_catalog_prices, calculate_markup_price, check_product_analogs]


class AntigravityPriceAgent:
    """Google Antigravity SDK-powered AI agent for customer price inquiries."""

    def __init__(
        self,
        store: Optional[CatalogStore] = None,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout_seconds: float = 12.0,
        max_model_calls: int = 4,
        max_tool_calls: int = 6,
        max_total_tokens: int = 16_000,
        enabled: Optional[bool] = None,
    ) -> None:
        self.store = store
        self.api_key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
        self.model = (model if model is not None else os.environ.get("ANTIGRAVITY_MODEL", "")).strip() or None
        self.timeout_seconds = max(2.0, float(timeout_seconds))
        self.max_model_calls = max(1, int(max_model_calls))
        self.max_tool_calls = max(1, int(max_tool_calls))
        self.max_total_tokens = max(1000, int(max_total_tokens))
        if enabled is None:
            self.enabled = os.environ.get("ANTIGRAVITY_AGENT_ENABLED", "0").strip() == "1"
        else:
            self.enabled = bool(enabled)

    @classmethod
    def from_env(cls, store: Optional[CatalogStore] = None) -> "AntigravityPriceAgent":
        return cls(store=store)

    def is_available(self) -> bool:
        """True only when explicitly enabled, not in local-only mode, SDK installed, and API key present."""
        return bool(
            self.enabled
            and not local_only()
            and ANTIGRAVITY_SDK_AVAILABLE
            and bool(self.api_key)
        )

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "sdk_installed": ANTIGRAVITY_SDK_AVAILABLE,
            "api_key_configured": bool(self.api_key),
            "local_only_blocked": local_only(),
            "ready": self.is_available(),
            "model": self.model or "sdk_default",
        }

    def _build_agent_config(self, tools: List[Callable[..., str]]) -> Any:
        kwargs: Dict[str, Any] = {
            "api_key": self.api_key,
            "tools": tools,
            "response_schema": AgentPriceResponse,
            "system_instructions": agy_types.TemplatedSystemInstructions(identity=SYSTEM_IDENTITY),
            "budget_config": agy_types.BudgetConfig(
                max_model_calls=self.max_model_calls,
                max_tool_calls=self.max_tool_calls,
                max_total_tokens=self.max_total_tokens,
            ),
        }
        # Follow Antigravity SDK guidance: only pass model explicitly when requested via config/env.
        if self.model:
            kwargs["model"] = self.model
        return LocalAgentConfig(**kwargs)

    async def answer_query(
        self,
        text: str,
        *,
        session_id: Optional[str] = None,
        store: Optional[CatalogStore] = None,
    ) -> Dict[str, Any]:
        """Process a customer inquiry with the Antigravity Agent and return a bot-compatible result dict."""
        query = str(text or "").strip()
        if not query or len(query) > 600:
            return {"ok": True, "should_reply": False, "reason": "invalid_length", "reply": "", "matches_count": 0}

        if contains_sensitive_pii(query):
            return {"ok": True, "should_reply": False, "reason": "pii_blocked", "reply": "", "matches_count": 0}

        if not self.is_available():
            return {
                "ok": False,
                "should_reply": False,
                "reason": "antigravity_agent_unavailable",
                "reply": "",
                "matches_count": 0,
            }

        active_store = store or self.store
        tools = build_catalog_tools(active_store) if active_store is not None else []
        config = self._build_agent_config(tools)

        try:
            async def _run() -> Optional[Dict[str, Any]]:
                async with Agent(config=config) as agent:
                    prompt = (
                        f"Session: {session_id or 'anon'}\n"
                        f"Customer message: {query}\n"
                        "Use the catalog tools to verify product availability and exact selling price, "
                        "then respond according to the required JSON schema."
                    )
                    response = await agent.chat(prompt)
                    data = await response.structured_output()
                    if isinstance(data, dict):
                        return data
                    raw_text = await response.text()
                    return {"intent": "price_lookup", "reply_text": raw_text}

            raw_result = await asyncio.wait_for(_run(), timeout=self.timeout_seconds)
        except asyncio.TimeoutError:
            logger.warning("Antigravity agent timed out after %.1fs", self.timeout_seconds)
            return {"ok": False, "should_reply": False, "reason": "agent_timeout", "reply": "", "matches_count": 0}
        except Exception as exc:
            logger.warning("Antigravity agent error: %s", type(exc).__name__)
            return {"ok": False, "should_reply": False, "reason": "agent_error", "reply": "", "matches_count": 0}

        if not raw_result:
            return {"ok": False, "should_reply": False, "reason": "empty_agent_output", "reply": "", "matches_count": 0}

        try:
            parsed = AgentPriceResponse.model_validate(raw_result)
        except Exception:
            parsed = AgentPriceResponse(
                intent=str(raw_result.get("intent") or "price_lookup"),
                reply_text=str(raw_result.get("reply_text") or ""),
            )

        if parsed.intent == "chitchat":
            return {
                "ok": True,
                "should_reply": False,
                "reason": "chitchat",
                "reply": "",
                "matches_count": 0,
                "router_level": 1,
                "router_provider": "antigravity_sdk",
                "router_model": self.model or "sdk_default",
            }

        # If the agent normalized typo queries and we have a CatalogStore, double-verify against live catalog
        if active_store is not None and parsed.normalized_queries and not parsed.reply_text:
            for nq in parsed.normalized_queries[:3]:
                det = active_store.handle_query(nq, include_admin=False, session_id=session_id)
                if det.get("should_reply") and det.get("reply"):
                    det["router_level"] = 1
                    det["router_provider"] = "antigravity_sdk+catalog"
                    det["router_model"] = self.model or "sdk_default"
                    det["normalized_queries"] = parsed.normalized_queries
                    return det

        safe_reply = sanitize_agent_reply(parsed.reply_text)
        if not safe_reply:
            return {
                "ok": True,
                "should_reply": False,
                "reason": "no_match",
                "reply": "",
                "matches_count": 0,
                "router_level": 1,
                "router_provider": "antigravity_sdk",
                "router_model": self.model or "sdk_default",
            }

        return {
            "ok": True,
            "should_reply": True,
            "reason": parsed.intent,
            "reply": safe_reply,
            "matches_count": max(len(parsed.matched_skus), 1 if not parsed.needs_clarification else 0),
            "normalized_queries": parsed.normalized_queries,
            "needs_clarification": parsed.needs_clarification,
            "router_level": 1,
            "router_provider": "antigravity_sdk",
            "router_model": self.model or "sdk_default",
        }
