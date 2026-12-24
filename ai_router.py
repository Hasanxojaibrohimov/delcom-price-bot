"""
100% Free Multi-Tier AI Router for AIDelcom (Telegram, Website, ChatGPT).

Zero paid APIs are ever used:
  - Tier 1 (Primary, <1ms, always available offline):
      Deterministic Uzbek / Russian / English NLU intent & parameter extractor.
      Handles:
        * budget_build ("800$ ga kompyuter xisoplab ber", "12 mln gaming monitor bilan")
        * no_price ("narxsiz tashlab ber", "без цен")
        * adjust_budget ("100$ arzonlashtir", "200$ qimmatroq", "arzonroq variant", "kuchliroq variant")
        * modify_part ("RAM 32GB qil", "RTX 5060 qo'y", "SSD 1TB qil", "monitor qo'sh", "monitorsiz qil")
        * Granular peripherals: monitor, keyboard, and mouse detected independently!
  - Tier 2 (Optional free-tier LLM fallback):
      Activates ONLY if a free-tier API key is set in env vars:
        1. GROQ_API_KEY       -> Groq free tier (llama-3.3-70b-versatile)
        2. GEMINI_API_KEY     -> Google AI Studio free tier (gemini-2.0-flash)
        3. OPENROUTER_API_KEY -> OpenRouter ":free" models ONLY
      Strictly extracts structured intent JSON; NEVER invents prices or stock.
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
    r"hisobla|xisopla|собрать|собер|конфиг|konfig|sistemnik|системник|\bpk\b|\bпк\b|\bpc\b)",
    re.I,
)

# Granular peripheral detectors (Requirement #6)
FULL_BUNDLE_RE = re.compile(
    r"(komplekt|комплект|to'liq|toliq|to‘liq|polniy|полный|hammasi\s+bilan|barcha\s+jihoz|periferiya\s+bilan|с\s+периферией)",
    re.I,
)
MONITOR_RE = re.compile(r"\b(monitor\w*|manitor\w*|монитор\w*|ekran\w*)", re.I)
KEYBOARD_RE = re.compile(r"\b(klaviatura\w*|klava\w*|клавиатур\w*|keyboard\w*)", re.I)
MOUSE_RE = re.compile(r"\b(mishka\w*|sichqoncha\w*|мышь|мышк\w*|mouse\w*)", re.I)

NO_MONITOR_RE = re.compile(r"(monitorsiz|без\s+монитора|faqat\s+blok|faqat\s+sistemnik|faqat\s+keys|только\s+системн|только\s+блок)", re.I)
NO_PERIPHERALS_RE = re.compile(r"(periferiyasiz|без\s+периферии|klaviaturasiz|mishkasiz|faqat\s+sistemnik|faqat\s+blok|только\s+системн)", re.I)

# Follow-up intent detectors (Requirements #9, #10, #11)
NO_PRICE_RE = re.compile(
    r"(narxsiz|narxlarsiz|narxini\s+ol\w*|narxisiz|без\s+цен\w*|только\s+список|faqat\s+ro['’`]?yxat)",
    re.I,
)
CHEAPER_RE = re.compile(
    r"(arzonroq|arzonlashtir|arzon\s+variant|kamaytir|tushir|дешевле|подешевле|сниз\w*|уменьш\w*)",
    re.I,
)
STRONGER_RE = re.compile(
    r"(kuchliroq|zo['’`]?rroq|qimmatroq|oshir|ko['’`]?tar|мощнее|помощнее|сильнее|дороже|улучш\w*)",
    re.I,
)
ALTERNATIVE_RE = re.compile(
    r"(muqobil|boshqa\s+variant|yana\s+variant|альтернатив|другой\s+вариант|intel\s+variant|amd\s+variant)",
    re.I,
)
MODIFY_ACTION_RE = re.compile(
    r"(qo['’`]?y\w*|qoy\w*|qil\w*|almashtir\w*|o['’`]?zgartir\w*|qo['’`]?sh\w*|qosh\w*|olib\s+tashla|постав\w*|замен\w*|добав\w*|убер\w*|сделай)",
    re.I,
)

# Budget extractors (USD and UZS)
USD_BUDGET_RE = re.compile(
    r"(?:\$\s*(\d{2,5}(?:[.,]\d+)?)|(\d{2,5}(?:[.,]\d+)?)\s*(?:\$|usd|dollar\w*|доллар\w*|y\.?e\.?|у\.?е\.?|ko['’`]?k))",
    re.I,
)
UZS_MLN_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:mln|million|млн|миллион\w*)", re.I)
UZS_RAW_RE = re.compile(r"(\d{1,3}(?:[\s.,]\d{3}){2})\s*(?:so['’`]?m|som|сум|uzs)?", re.I)


@dataclass
class RoutedIntent:
    intent: str  # "budget_build" | "no_price" | "adjust_budget" | "modify_part" | "alternative" | "other"
    budget_usd: Optional[float] = None
    budget_delta_usd: Optional[float] = None
    role: str = "universal"
    with_monitor: bool = False
    with_keyboard: bool = False
    with_mouse: bool = False
    explicit_no_monitor: bool = False
    explicit_no_peripherals: bool = False
    prefer_platform: Optional[str] = None  # "intel" | "amd" | None
    alternative_dir: Optional[str] = None  # "cheaper" | "stronger" | "other_platform"
    modify_text: str = ""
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

    def extract_usd_amount(self, text: str, usd_rate: float, min_val: float = 100.0) -> Optional[float]:
        m_usd = USD_BUDGET_RE.search(text)
        if m_usd:
            raw = (m_usd.group(1) or m_usd.group(2) or "").replace(",", ".")
            try:
                val = float(raw)
                if min_val <= val <= 50000:
                    return val
            except ValueError:
                pass

        m_mln = UZS_MLN_RE.search(text)
        if m_mln:
            try:
                mln = float(m_mln.group(1).replace(",", "."))
                uzs = mln * 1_000_000
                if 500_000 <= uzs <= 500_000_000 and usd_rate > 1000:
                    val = round(uzs / usd_rate, 0)
                    if val >= min_val:
                        return val
            except ValueError:
                pass

        m_uzs = UZS_RAW_RE.search(text)
        if m_uzs:
            digits = re.sub(r"[^\d]", "", m_uzs.group(1))
            if digits:
                uzs = float(digits)
                if 500_000 <= uzs <= 500_000_000 and usd_rate > 1000:
                    val = round(uzs / usd_rate, 0)
                    if val >= min_val:
                        return val

        return None

    def extract_role(self, text: str) -> str:
        for role, pattern in ROLE_PATTERNS:
            if pattern.search(text):
                return role
        return "universal"

    def extract_platform_pref(self, text: str) -> Optional[str]:
        low = text.lower()
        has_intel = bool(re.search(r"\bintel\b", low))
        has_amd = bool(re.search(r"\b(amd|ryzen)\b", low))
        if has_intel and not has_amd:
            return "intel"
        if has_amd and not has_intel:
            return "amd"
        return None

    def extract_peripherals(self, text: str) -> tuple[bool, bool, bool, bool, bool]:
        no_mon = bool(NO_MONITOR_RE.search(text))
        no_periph = bool(NO_PERIPHERALS_RE.search(text))
        full = bool(FULL_BUNDLE_RE.search(text))

        with_mon = (not no_mon) and (full or bool(MONITOR_RE.search(text)))
        with_kb = (not no_periph) and (full or bool(KEYBOARD_RE.search(text)))
        with_ms = (not no_periph) and (full or bool(MOUSE_RE.search(text)))
        return with_mon, with_kb, with_ms, no_mon, no_periph

    def route_local(
        self,
        text: str,
        usd_rate: float = 12250.0,
        has_session: bool = False,
    ) -> RoutedIntent:
        s = text.strip()
        if not s:
            return RoutedIntent(intent="other", provider_used="local_nlu")

        # 1) "Narxsiz tashlab ber" (Requirement #10)
        if NO_PRICE_RE.search(s):
            return RoutedIntent(intent="no_price", provider_used="local_nlu")

        budget = self.extract_usd_amount(s, usd_rate, min_val=100.0)
        delta_amt = self.extract_usd_amount(s, usd_rate, min_val=20.0)
        role = self.extract_role(s)
        pref_plat = self.extract_platform_pref(s)
        with_mon, with_kb, with_ms, no_mon, no_periph = self.extract_peripherals(s)
        has_build_words = bool(BUILD_INTENT_RE.search(s))

        # 2) Stateful follow-ups when chat already has a previous build (Requirements #9, #11)
        if has_session:
            # 2a) Relative budget adjustment: "100$ arzonlashtir", "200$ qimmatroq", "150$ qo'sh"
            if delta_amt is not None and not has_build_words:
                if CHEAPER_RE.search(s):
                    return RoutedIntent(
                        intent="adjust_budget",
                        budget_delta_usd=-delta_amt,
                        provider_used="local_nlu",
                    )
                if STRONGER_RE.search(s) or re.search(r"(qo['’`]?sh|qosh|добав)", s, re.I):
                    return RoutedIntent(
                        intent="adjust_budget",
                        budget_delta_usd=+delta_amt,
                        provider_used="local_nlu",
                    )

            # 2b) Cheaper / Stronger / Rival-platform alternative without explicit new budget
            if budget is None and not MODIFY_ACTION_RE.search(s):
                if CHEAPER_RE.search(s):
                    return RoutedIntent(
                        intent="alternative",
                        alternative_dir="cheaper",
                        prefer_platform=pref_plat,
                        provider_used="local_nlu",
                    )
                if STRONGER_RE.search(s):
                    return RoutedIntent(
                        intent="alternative",
                        alternative_dir="stronger",
                        prefer_platform=pref_plat,
                        provider_used="local_nlu",
                    )
                if ALTERNATIVE_RE.search(s) or (pref_plat and len(s.split()) <= 5):
                    return RoutedIntent(
                        intent="alternative",
                        alternative_dir="other_platform",
                        prefer_platform=pref_plat,
                        provider_used="local_nlu",
                    )

            # 2c) Component / peripheral modification: "RAM 32GB qil", "RTX 5060 qo'y", "monitor qo'sh", "monitorsiz qil"
            if budget is None and (MODIFY_ACTION_RE.search(s) or no_mon or (len(s.split()) <= 5 and (with_mon or with_kb or with_ms))):
                return RoutedIntent(
                    intent="modify_part",
                    with_monitor=with_mon,
                    with_keyboard=with_kb,
                    with_mouse=with_ms,
                    explicit_no_monitor=no_mon,
                    explicit_no_peripherals=no_periph,
                    modify_text=s,
                    provider_used="local_nlu",
                )

        # 3) Fresh Budget PC Build: "800$ ga kompyuter xisoplab ber", "900$ gaming", etc.
        if budget is not None and (has_build_words or role != "universal" or with_mon or with_kb or with_ms):
            return RoutedIntent(
                intent="budget_build",
                budget_usd=budget,
                role=role,
                with_monitor=with_mon,
                with_keyboard=with_kb,
                with_mouse=with_ms,
                explicit_no_monitor=no_mon,
                explicit_no_peripherals=no_periph,
                prefer_platform=pref_plat,
                provider_used="local_nlu",
            )

        return RoutedIntent(intent="other", provider_used="local_nlu")

    async def route_async(
        self,
        text: str,
        usd_rate: float = 12250.0,
        has_session: bool = False,
    ) -> RoutedIntent:
        """Fast local NLU first; optional FREE cloud LLM fallback only if needed & key is set."""
        local = self.route_local(text, usd_rate, has_session=has_session)
        if local.intent != "other":
            return local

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
            "with_monitor (bool), with_keyboard (bool), with_mouse (bool). "
            "Set intent='budget_build' ONLY if the user asks to assemble/recommend a PC for a budget. "
            "Return valid minified JSON only."
        )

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

        if self.gemini_key:
            res = await self._call_gemini_free(system_prompt, text)
            if res is not None:
                return res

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
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "temperature": 0,
                        "max_tokens": 140,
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
                        "contents": [{"parts": [{"text": f"{system_prompt}\n\nUser message: {user_text[:400]}"}]}],
                        "generationConfig": {"temperature": 0, "maxOutputTokens": 140},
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
        if str(obj.get("intent", "other")) != "budget_build":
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
            with_keyboard=bool(obj.get("with_keyboard", False)),
            with_mouse=bool(obj.get("with_mouse", False)),
            provider_used=provider_name,
        )
