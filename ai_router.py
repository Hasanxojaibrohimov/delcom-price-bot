"""
100% Free Multi-Tier AI Router for AIDelcom Telegram Price Bot.

Zero paid APIs are ever used:
  - Tier 1 (Primary, <1ms, always available offline):
      Deterministic Uzbek / Russian / English NLU intent & parameter extractor.
  - Tier 2 (Optional free-tier LLM fallback for complex natural language):
      Automatically activates ONLY if a free-tier API key is set in env vars:
        1. GROQ_API_KEY       -> Groq free tier (llama-3.3-70b-versatile)
        2. GEMINI_API_KEY     -> Google AI Studio free tier (gemini-2.0-flash)
        3. OPENROUTER_API_KEY -> OpenRouter ":free" models ONLY
      Strictly extracts structured intent JSON (budget, role, peripherals).
      NEVER invents prices, stock, or hardware models.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import List, Optional

logger = logging.getLogger("delcom-ai-router")

ROLE_PATTERNS = [
    ("render", re.compile(r"\b(render|рендер|3d\s*max|3ds\s*max|blender|lumion|cinema\s*4d|houdini|v-?ray|corona|arxitekt|архитект|autocad|revit|premiere|after\s*effects|davinci|video\s*montaj|видео\s*монтаж)\b", re.I)),
    ("design", re.compile(r"\b(dizayn|design|дизайн|photoshop|illustrator|corel|figma|grafik|график|montaj|монтаж|foto|фотошоп)\b", re.I)),
    ("office", re.compile(r"\b(ofis|office|офис|buxgalter|бухгалтер|1c|1с|ish\s+uchun|o'qish|oqish|учеб|учёб|word|excel|dars\s+uchun|oddiy)\b", re.I)),
    ("gaming", re.compile(r"\b(gaming|gamer|geymer|геймер|игров|igrovoy|o'yin|oyin|o‘yin|игра|игр|cs2|csgo|dota|pubg|gta|valorant|cyberpunk|warzone|fortnite|fps)\b", re.I)),
]

BUILD_INTENT_RE = re.compile(
    r"(kompyuter|komp|компьютер|комп|sborka|сборк|yig['’`]?ib|yigib|yigish|yig['’`]?ish|terib|terish|"
    r"собрать|собер|конфиг|konfig|sistemnik|системник|pk\b|пк\b|pc\b)",
    re.I,
)

WITH_MONITOR_RE = re.compile(
    r"(\bmonitor\w*|\bmanitor\w*|\bмонитор\w*|\bekran\w*|"
    r"komplekt|комплект|to'liq|toliq|to‘liq|polniy|полный|hammasi\s+bilan|barcha\s+jihoz)",
    re.I,
)

WITH_PERIPHERALS_RE = re.compile(
    r"(klaviatura|клавиатур|mishka|мышь|мышк|periferiy|перифери|komplekt|комплект|to'liq|toliq|to‘liq|polniy|полный|hammasi\s+bilan)",
    re.I,
)

NO_PERIPHERALS_RE = re.compile(
    r"(monitorsiz|без\s+монитора|faqat\s+blok|faqat\s+sistemnik|faqat\s+keys|только\s+системн|только\s+блок|periferiyasiz|без\s+периферии)",
    re.I,
)

# Budget extractors (USD and UZS)
USD_BUDGET_RE = re.compile(
    r"(?:\$\s*(\d{3,5}(?:[.,]\d+)?)|(\d{3,5}(?:[.,]\d+)?)\s*(?:\$|usd|dollar\w*|доллар\w*|y\.?e\.?|у\.?е\.?|ko['’`]?k))",
    re.I,
)

UZS_MLN_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:mln|million|млн|миллион\w*)",
    re.I,
)

UZS_RAW_RE = re.compile(
    r"(\d{1,3}(?:[\s.,]\d{3}){2})\s*(?:so['’`]?m|som|сум|uzs)?",
    re.I,
)


@dataclass
class RoutedIntent:
    intent: str  # "budget_build" | "other"
    budget_usd: Optional[float] = None
    role: str = "universal"  # "gaming" | "office" | "design" | "render" | "universal"
    with_monitor: bool = False
    with_peripherals: bool = False
    explicit_no_peripherals: bool = False
    provider_used: str = "local_nlu"


class FreeAIRouter:
    """Routes user messages using free deterministic NLU + optional free-tier LLM fallback."""

    def __init__(self) -> None:
        self.groq_key = os.environ.get("GROQ_API_KEY", "").strip()
        self.gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()

    def active_providers(self) -> List[str]:
        providers = ["local_nlu (bepul, offline)"]
        if self.groq_key:
            providers.append("groq_free (llama-3.3-70b)")
        if self.gemini_key:
            providers.append("gemini_free (gemini-2.0-flash)")
        if self.openrouter_key:
            providers.append("openrouter_free (:free)")
        return providers

    def extract_budget_usd(self, text: str, usd_rate: float) -> Optional[float]:
        # 1) Explicit USD amount (e.g. "$900", "900$", "1500 dollar", "2000 y.e.")
        m_usd = USD_BUDGET_RE.search(text)
        if m_usd:
            raw = (m_usd.group(1) or m_usd.group(2) or "").replace(",", ".")
            try:
                val = float(raw)
                if 100 <= val <= 50000:
                    return val
            except ValueError:
                pass

        # 2) UZS in millions (e.g. "12 mln", "15.5 million")
        m_mln = UZS_MLN_RE.search(text)
        if m_mln:
            try:
                mln = float(m_mln.group(1).replace(",", "."))
                uzs = mln * 1_000_000
                if 2_000_000 <= uzs <= 500_000_000 and usd_rate > 1000:
                    return round(uzs / usd_rate, 0)
            except ValueError:
                pass

        # 3) Raw UZS (e.g. "12 000 000 so'm")
        m_uzs = UZS_RAW_RE.search(text)
        if m_uzs:
            digits = re.sub(r"[^\d]", "", m_uzs.group(1))
            if digits:
                uzs = float(digits)
                if 2_000_000 <= uzs <= 500_000_000 and usd_rate > 1000:
                    return round(uzs / usd_rate, 0)

        return None

    def extract_role(self, text: str) -> str:
        for role, pattern in ROLE_PATTERNS:
            if pattern.search(text):
                return role
        return "universal"

    def route_local(self, text: str, usd_rate: float = 12250.0) -> RoutedIntent:
        budget = self.extract_budget_usd(text, usd_rate)
        role = self.extract_role(text)
        has_build_words = bool(BUILD_INTENT_RE.search(text))
        explicit_no = bool(NO_PERIPHERALS_RE.search(text))
        with_mon = (not explicit_no) and bool(WITH_MONITOR_RE.search(text))
        with_periph = (not explicit_no) and bool(WITH_PERIPHERALS_RE.search(text))
        # If user asked for keyboard/mouse + monitor or "komplekt" / "to'liq"
        if with_mon and re.search(r"(komplekt|комплект|to'liq|toliq|to‘liq|polniy|полный|hammasi\s+bilan)", text, re.I):
            with_periph = True

        # Trigger budget PC builder if we have a budget + (build keyword OR role keyword)
        if budget is not None and (has_build_words or role != "universal"):
            return RoutedIntent(
                intent="budget_build",
                budget_usd=budget,
                role=role,
                with_monitor=with_mon,
                with_peripherals=with_periph,
                explicit_no_peripherals=explicit_no,
                provider_used="local_nlu",
            )

        return RoutedIntent(intent="other", provider_used="local_nlu")

    async def route_async(self, text: str, usd_rate: float = 12250.0) -> RoutedIntent:
        """
        First runs fast local NLU. Only invokes optional FREE cloud LLM tier if
        message looks like a budget/PC build query that local NLU could not cleanly parse.
        """
        local = self.route_local(text, usd_rate)
        if local.intent == "budget_build":
            return local

        # Only consider free LLM fallback if message mentions PC/build/budget words and a free key exists
        if not (self.groq_key or self.gemini_key or self.openrouter_key):
            return local
        if not (BUILD_INTENT_RE.search(text) or re.search(r"\d{3,}", text)):
            return local

        llm_res = await self._try_free_llm_extract(text, usd_rate)
        return llm_res if llm_res is not None else local

    async def _try_free_llm_extract(self, text: str, usd_rate: float) -> Optional[RoutedIntent]:
        system_prompt = (
            "You are an intent classifier for a computer hardware shop in Uzbekistan. "
            "Extract JSON ONLY with keys: intent ('budget_build' or 'other'), "
            "budget_usd (number or null; convert UZS using 1 USD = "
            f"{int(usd_rate)} UZS), role ('gaming'|'office'|'design'|'render'|'universal'), "
            "with_monitor (bool), with_peripherals (bool). "
            "Set intent='budget_build' ONLY if the user asks to assemble/recommend a PC for a budget. "
            "Return valid minified JSON only."
        )

        # 1) Groq Free Tier
        if self.groq_key:
            res = await self._call_openai_compat(
                url="https://api.groq.com/openai/v1/chat/completions",
                api_key=self.groq_key,
                model="llama-3.3-70b-versatile",
                system_prompt=system_prompt,
                user_text=text,
                provider_name="groq_free",
            )
            if res is not None:
                return res

        # 2) Google Gemini AI Studio Free Tier
        if self.gemini_key:
            res = await self._call_gemini_free(system_prompt, text)
            if res is not None:
                return res

        # 3) OpenRouter Free Tier (:free models ONLY)
        if self.openrouter_key:
            res = await self._call_openai_compat(
                url="https://openrouter.ai/api/v1/chat/completions",
                api_key=self.openrouter_key,
                model="meta-llama/llama-3.3-70b-instruct:free",
                system_prompt=system_prompt,
                user_text=text,
                provider_name="openrouter_free",
            )
            if res is not None:
                return res

        return None

    async def _call_openai_compat(
        self,
        url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        user_text: str,
        provider_name: str,
    ) -> Optional[RoutedIntent]:
        try:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=4)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "temperature": 0,
                        "max_tokens": 120,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_text[:400]},
                        ],
                    },
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                    content = data["choices"][0]["message"]["content"]
                    return self._parse_llm_json(content, provider_name)
        except Exception as exc:
            logger.debug("Free router %s fallback skipped: %s", provider_name, exc)
            return None

    async def _call_gemini_free(self, system_prompt: str, user_text: str) -> Optional[RoutedIntent]:
        try:
            import aiohttp

            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"gemini-2.0-flash:generateContent?key={self.gemini_key}"
            )
            timeout = aiohttp.ClientTimeout(total=4)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    json={
                        "contents": [
                            {"parts": [{"text": f"{system_prompt}\n\nUser message: {user_text[:400]}"}]}
                        ],
                        "generationConfig": {"temperature": 0, "maxOutputTokens": 120},
                    },
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
                    content = data["candidates"][0]["content"]["parts"][0]["text"]
                    return self._parse_llm_json(content, "gemini_free")
        except Exception as exc:
            logger.debug("Free router gemini_free fallback skipped: %s", exc)
            return None

    def _parse_llm_json(self, content: str, provider_name: str) -> Optional[RoutedIntent]:
        m = re.search(r"\{[\s\S]*\}", content or "")
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except Exception:
            return None
        intent = str(obj.get("intent", "other"))
        if intent != "budget_build":
            return RoutedIntent(intent="other", provider_used=provider_name)
        budget = obj.get("budget_usd")
        if budget is None:
            return None
        try:
            budget_f = float(budget)
        except (TypeError, ValueError):
            return None
        role = str(obj.get("role", "universal")).lower()
        if role not in ("gaming", "office", "design", "render", "universal"):
            role = "universal"
        return RoutedIntent(
            intent="budget_build",
            budget_usd=budget_f,
            role=role,
            with_monitor=bool(obj.get("with_monitor", False)),
            with_peripherals=bool(obj.get("with_peripherals", False)),
            provider_used=provider_name,
        )
