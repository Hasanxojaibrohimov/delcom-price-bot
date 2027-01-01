"""
AIDelcom V5 — Smart Model Router (Level 0 / Level 1 / Level 2) & AI Context Minimizer.

3-Level Hybrid Routing Architecture:
  - Level 0 (0 tokens, <5ms, offline Python + Regex + RapidFuzz):
      * Product search & price lookup
      * Stock availability check
      * Price comparison ("A vs B", "qaysi arzon", "solishtir")
      * Multi-item / configuration quote calculation
      * Autonomous budget PC build ($500-$5000) & stateful follow-ups
      * Export requests (table, Excel, PDF) & no-price resends
      * Rule-based technical analog selection
  - Level 1 (Cheap / Free Fast AI — compact JSON, low max_tokens, single call):
      * Complex typos unresolved by RapidFuzz
      * Mixed Uzbek / Russian / English unstructured queries
      * Extracting product list from long unstructured technical text
      * Ambiguous intent classification
      Providers: Groq (llama-3.1-8b-instant), Gemini (gemini-2.0-flash-lite),
                 OpenRouter (:free), optional OpenAI (gpt-4o-mini).
  - Level 2 (Strong AI — ONLY when rules & Level 1 are insufficient):
      * Complex tender / RFP requirements ("tender", "texnik topshiriq", "ТЗ")
      * Non-standard configurations (multi-GPU AI, server, ECC/RAID)
      * Technical analog selection when deterministic rules have low confidence
        (receives ONLY top 5-10 locally pre-filtered candidates — NEVER full catalog!)
      Providers: Groq (llama-3.3-70b-versatile), Gemini (gemini-2.0-flash / 2.5-flash),
                 OpenRouter (:free), optional OpenAI (gpt-4o).

Strict Guarantees:
  - Never sends full product catalog or unnecessary chat history to any AI model.
  - Respects APIGuard daily/monthly cost caps, user rate limits, and free-tier quotas.
  - Zero infinite retry loops (single bounded request per provider with tight timeout).
  - When API limits are exhausted, automatically degrades to Level 0 local search.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from v6.ai_switch import AISwitch, local_only
from v6.memory_optimizer import compact_prompt_text, prune_expired_monotonic
from smart_cache import APIGuard, estimate_tokens

logger = logging.getLogger("delcom-ai-router")

# 20-provider catalog. Only explicitly free, production-eligible accounts
# may enter the live chain. Paid or evaluation-only entries are informational.
V7_PROVIDER_CATALOG = {
    "groq": "free_account_required",
    "cloudflare": "free_account_required",
    "gemini": "free_account_required",
    "openrouter": "free_models_only",
    "cerebras": "trial_hard_stop_required",
    "sambanova": "free_hard_stop_required",
    "siliconflow": "free_hard_stop_required",
    "alibaba": "free_hard_stop_required",
    "hyperbolic": "free_hard_stop_required",
    "vercel": "free_hard_stop_required",
    "hetzner": "free_hard_stop_required",
    "huggingface": "free_hard_stop_required",
    "ollama": "free_hard_stop_required",
    "nvidia": "evaluation_only_disabled",
    "cohere": "evaluation_only_disabled",
    "mistral": "paid_disabled",
    "deepseek": "paid_disabled",
    "openai": "paid_disabled",
    "anthropic": "paid_disabled",
    "xai": "paid_disabled",
}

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

# Granular peripheral detectors
FULL_BUNDLE_RE = re.compile(
    r"(komplekt|комплект|to'liq|toliq|to‘liq|polniy|полный|hammasi\s+bilan|barcha\s+jihoz|periferiya\s+bilan|с\s+периферией)",
    re.I,
)
MONITOR_RE = re.compile(r"\b(monitor\w*|manitor\w*|монитор\w*|ekran\w*)", re.I)
KEYBOARD_RE = re.compile(r"\b(klaviatura\w*|klava\w*|клавиатур\w*|keyboard\w*)", re.I)
MOUSE_RE = re.compile(r"\b(mishka\w*|sichqoncha\w*|мышь|мышк\w*|mouse\w*)", re.I)

NO_MONITOR_RE = re.compile(r"(monitorsiz|без\s+монитора|faqat\s+blok|faqat\s+sistemnik|faqat\s+keys|только\s+системн|только\s+блок)", re.I)
NO_PERIPHERALS_RE = re.compile(r"(periferiyasiz|без\s+периферии|klaviaturasiz|mishkasiz|faqat\s+sistemnik|faqat\s+blok|только\s+системн)", re.I)

# Follow-up intent detectors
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

# V5 Intents: Compare, Technical Analog, Table/Excel/PDF Export, Tender/Non-Standard (Level 2)
COMPARE_RE = re.compile(
    r"(\bvs\b|solishtir\w*|taqqosla\w*|farqi\s+nima|qaysi\s+(?:arzon|yaxshi|kuchli)|сравни\w*|что\s+дешевле|или\s+лучше)",
    re.I,
)
ANALOG_RE = re.compile(
    r"(\banalog\w*|\bаналог\w*|o['’`]?rniga|orniga|o['’`]?xshash|oxshash|almashtirsa\s+bo['’`]?ladigan|замен[ауы]\s|эквивалент|equivalent)",
    re.I,
)
EXPORT_EXCEL_RE = re.compile(r"(\bexcel\b|\bxlsx\b|eksel\w*|эксел\w*)", re.I)
EXPORT_PDF_RE = re.compile(r"(\bpdf\b|пдф)", re.I)
EXPORT_TABLE_RE = re.compile(r"(jadval\w*|таблиц\w*|table\s+format)", re.I)

TENDER_RE = re.compile(
    r"(\btender\w*|\bтендер\w*|texnik\s+topshiriq|тех\s*задан|техническ\w*\s+задан|\bтз\b|"
    r"davlat\s+xarid|госзакуп|spetsifikatsiy|спецификац|lot\s*№|лот\s*№|kamida\s+\d+\s*yadro|не\s+менее\s+\d+\s*ядер)",
    re.I,
)
NONSTANDARD_RE = re.compile(
    r"(\bxeon\b|\bepyc\b|\bthreadripper\b|\bquadro\b|\brtx\s*a\d{4}\b|\bh100\b|\ba100\b|"
    r"multi[- ]?gpu|2\s*ta\s*rtx|4\s*ta\s*rtx|\becc\b|\braid\s*\d|\bserver\b|\bсервер\b|"
    r"nas\s+server|ai\s+workstation|llm\s+server|нейросет)",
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
    intent: str  # budget_build | no_price | adjust_budget | modify_part | alternative | compare | analog | export_excel | export_pdf | tender | extract_items | other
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
    want_table: bool = False
    compare_queries: List[str] = field(default_factory=list)
    analog_target: str = ""
    extracted_items: List[str] = field(default_factory=list)
    selected_ids: List[int] = field(default_factory=list)
    ai_notes: str = ""
    # V5 Router & Token Telemetry Metadata
    level: int = 0                         # 0 = zero-AI, 1 = cheap/free AI, 2 = strong AI
    provider_used: str = "local_nlu"
    model_used: str = "local_nlu"
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cache_hit: bool = False
    fallback_reason: str = ""


class SmartModelRouter:
    """
    V5 Hybrid 3-Level Smart Model Router.
    Resolves 80-90%+ of requests at Level 0 (0 tokens, <5ms).
    Escalates to Level 1 or Level 2 ONLY when strictly necessary and permitted by APIGuard.
    """

    def __init__(self, guard: Optional[APIGuard] = None) -> None:
        self.groq_key = os.environ.get("GROQ_API_KEY", "").strip()
        self.gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        self.openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        self.cloudflare_key = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
        self.cloudflare_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self.cerebras_key = os.environ.get("CEREBRAS_API_KEY", "").strip()
        # Provider accounts must be independently verified as free-only.
        # An API key alone cannot establish billing status.
        self.free_accounts = set(os.environ.get("AI_FREE_PROVIDERS", "").lower().replace(" ", "").split(","))
        self.guard = guard
        self._cooldown = {}
        self.ai_switch = AISwitch(self._cooldown)
        self._free_models = []
        self._free_models_until = 0.0
        self.portkey_enabled = not local_only() and os.environ.get("V7_USE_PORTKEY") == "1"

    def _portkey_route(self, url, model):
        """Private self-hosted Portkey transport; never forwards keys to arbitrary hosts."""
        if local_only() or not self.portkey_enabled:
            return None
        base = os.environ.get("PORTKEY_BASE_URL", "").rstrip("/")
        if base not in ("http://portkey.railway.internal:8787/v1", "http://127.0.0.1:8787/v1", "http://localhost:8787/v1"):
            return None
        if url == "https://api.groq.com/openai/v1/chat/completions" and model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b"):
            provider = "groq"
        elif url == "https://openrouter.ai/api/v1/chat/completions" and (model == "openrouter/free" or model.endswith(":free")):
            provider = "openrouter"
        else:
            return None
        return (base + "/chat/completions", {"x-portkey-provider": provider})



    async def _refresh_free_models(self):
        import time
        if local_only() or not self.openrouter_key or time.monotonic() < self._free_models_until:
            return
        # No stale catalog use after refresh failure.
        self._free_models = []
        self._free_models_until = time.monotonic() + 300
        try:
            from v6.free_model_pool import discover_free_models
            self._free_models = await discover_free_models()
        except Exception:
            pass

    async def _call_free_litellm(self, model, api_key, provider="openrouter", api_base="https://openrouter.ai/api/v1", **kwargs):
        if local_only():
            return None
        from v6.free_model_pool import free_litellm_model
        target = free_litellm_model(provider, model)
        if not target:
            return None
        try:
            import litellm
            call_kwargs = dict(
                model=target,
                api_key=api_key,
                messages=[
                    {"role": "system", "content": compact_prompt_text(kwargs["system_prompt"], max_chars=420)},
                    {"role": "user", "content": compact_prompt_text(kwargs["user_text"], max_chars=1000)},
                ],
                max_tokens=min(int(kwargs["max_tokens"]), 360),
                temperature=0,
                timeout=5,
                num_retries=0,
            )
            if api_base:
                call_kwargs["api_base"] = api_base
            response = await litellm.acompletion(**call_kwargs)
            content = response.choices[0].message.content
            usage = response.usage
            return self._parse_llm_json(
                content,
                provider_name=kwargs["provider_name"],
                model=model,
                level=kwargs["level"],
                in_tok=int(getattr(usage, "prompt_tokens", 0) or 0),
                out_tok=int(getattr(usage, "completion_tokens", 0) or 0),
                is_analog=kwargs["is_analog"],
            )
        except Exception:
            return None


    def _provider_chain(self, level: int):
        if local_only():
            return []
        from datetime import date
        chain = []
        if self.groq_key and "groq" in self.free_accounts and os.environ.get("GROQ_FREE_HARD_STOP") == "1":
            models = ("openai/gpt-oss-20b",) if level == 1 else ("openai/gpt-oss-120b",)
            for model in models:
                chain.append(("groq", "https://api.groq.com/openai/v1/chat/completions", self.groq_key, model))
        if self.cloudflare_key and self.cloudflare_account and "cloudflare" in self.free_accounts and os.environ.get("CLOUDFLARE_FREE_HARD_STOP") == "1" and re.fullmatch(r"[a-fA-F0-9]{32}", self.cloudflare_account):
            chain.append(("cloudflare", f"https://api.cloudflare.com/client/v4/accounts/{self.cloudflare_account}/ai/v1/chat/completions", self.cloudflare_key, "@cf/openai/gpt-oss-20b"))
        if self.gemini_key and "gemini" in self.free_accounts and os.environ.get("GEMINI_FREE_HARD_STOP") == "1":
            model = os.environ.get("GEMINI_FREE_MODEL", "").strip()
            if re.fullmatch(r"gemini-[a-zA-Z0-9.\-]+", model):
                chain.append(("gemini", "", self.gemini_key, model))
        if self.openrouter_key:
            chain.append(("openrouter", "https://openrouter.ai/api/v1/chat/completions", self.openrouter_key, "openrouter/free"))
        if self.cerebras_key and "cerebras" in self.free_accounts and os.environ.get("CEREBRAS_FREE_HARD_STOP") == "1":
            # Trial credits are temporary, not a renewable free tier.
            try:
                expires = date.fromisoformat(os.environ.get("CEREBRAS_TRIAL_EXPIRES", ""))
                model = os.environ.get("CEREBRAS_TRIAL_MODEL", "").strip()
                if date.today() < expires and model:
                    chain.append(("cerebras", "https://api.cerebras.ai/v1/chat/completions", self.cerebras_key, model))
            except ValueError:
                pass
        # Additional OpenAI-compatible adapters. No arbitrary URL or paid fallback.
        # Accounts, model IDs and production-use permission are verified separately.
        # Evaluation-only / paid-only providers are intentionally excluded from live routing.
        extra = {
            "sambanova": ("https://api.sambanova.ai/v1/chat/completions", "SAMBANOVA"),
            "siliconflow": ("https://api.siliconflow.com/v1/chat/completions", "SILICONFLOW"),
            "alibaba": ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions", "DASHSCOPE"),
            "hyperbolic": ("https://api.hyperbolic.xyz/v1/chat/completions", "HYPERBOLIC"),
            "vercel": ("https://ai-gateway.vercel.sh/v1/chat/completions", "VERCEL_AI"),
            "hetzner": ("https://inference.hetzner.com/api/v1/chat/completions", "HETZNER_AI"),
            "huggingface": ("https://router.huggingface.co/v1/chat/completions", "HF"),
            "ollama": ("https://ollama.com/v1/chat/completions", "OLLAMA"),
        }
        for provider, (url, prefix) in extra.items():
            if provider not in self.free_accounts:
                continue
            key = os.environ.get(prefix + "_API_KEY", "").strip()
            model = os.environ.get(prefix + "_FREE_MODEL", "").strip()
            # Requires explicit confirmation that provider hard-stops at free quota.
            if key and model and os.environ.get(prefix + "_FREE_HARD_STOP") == "1":
                chain.append((provider, url, key, model))
        return chain

    def has_ai_provider(self) -> bool:
        return bool(self._provider_chain(1) or self._provider_chain(2))

    def switch_status(self):
        prefixes = {
            "groq": "GROQ_API_KEY", "cloudflare": "CLOUDFLARE_API_TOKEN",
            "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY",
            "cerebras": "CEREBRAS_API_KEY", "sambanova": "SAMBANOVA_API_KEY",
            "siliconflow": "SILICONFLOW_API_KEY", "alibaba": "DASHSCOPE_API_KEY",
            "hyperbolic": "HYPERBOLIC_API_KEY", "vercel": "VERCEL_AI_API_KEY",
            "hetzner": "HETZNER_AI_API_KEY", "huggingface": "HF_API_KEY",
            "ollama": "OLLAMA_API_KEY", "nvidia": "NVIDIA_API_KEY",
            "cohere": "COHERE_API_KEY", "mistral": "MISTRAL_API_KEY",
            "deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY", "xai": "XAI_API_KEY",
        }
        credentials = {name: bool(os.environ.get(key)) for name, key in prefixes.items()}
        team_ready = self.ai_switch.can_team(
            2, self.ai_switch.order(self._provider_chain(2)), self.ai_switch.team_enabled
        )
        return {
            "provider_registry": self.ai_switch.status(V7_PROVIDER_CATALOG,
                self._provider_chain(1) + self._provider_chain(2), credentials),
            "team_mode": self.ai_switch.team_enabled,
            "team_ready": team_ready,
            "checks": self.ai_switch.diagnostics(),
            "local_first": True, "max_attempts": self.ai_switch.max_attempts,
            "discovered_free_models": len(self._free_models),
            "portkey": "configured_unverified" if self.portkey_enabled else "inactive",
            "litellm": "configured_unverified" if not local_only() and os.environ.get("V7_USE_LITELLM") == "1" else "inactive",
        }

    def active_providers(self) -> List[str]:
        if local_only():
            return ["Mahalliy qidiruv, matn tahlili va kompyuter yig‘ish",
                    "Hujjat, OCR va mahalliy Whisper",
                    "Tashqi AI so‘rovlari bloklangan"]
        providers = ["L0: local_nlu + rapidfuzz + rules (0 token, offline)"]
        for level in (1, 2):
            providers.extend(f"L{level}: {name}/{model} (configured; live quota unverified)" for name, _, _, model in self._provider_chain(level))
        if self.portkey_enabled:
            providers.append("Portkey: private gateway transport enabled (live status unverified)")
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

    def extract_peripherals(self, text: str) -> Tuple[bool, bool, bool, bool, bool]:
        no_mon = bool(NO_MONITOR_RE.search(text))
        no_periph = bool(NO_PERIPHERALS_RE.search(text))
        full = bool(FULL_BUNDLE_RE.search(text))

        with_mon = (not no_mon) and (full or bool(MONITOR_RE.search(text)))
        with_kb = (not no_periph) and (full or bool(KEYBOARD_RE.search(text)))
        with_ms = (not no_periph) and (full or bool(MOUSE_RE.search(text)))
        return with_mon, with_kb, with_ms, no_mon, no_periph

    def extract_compare_targets(self, text: str) -> List[str]:
        """Extract 2+ product names from comparison queries like 'RTX 5060 vs RTX 4060' or 'i5 12400f va Ryzen 5 5600 solishtir'."""
        cleaned = re.sub(
            r"\b(solishtir\w*|taqqosla\w*|narx\w*|farqi\s+nima|qaysi\s+(?:arzon|yaxshi|kuchli)|сравни\w*|что\s+дешевле|или\s+лучше)\b",
            " ",
            text,
            flags=re.I,
        )
        parts = re.split(r"\s+(?:vs\.?|va|yoki|bilan|и|или|/)\s+", cleaned, flags=re.I)
        out = [p.strip(" ?!,.-") for p in parts if len(p.strip(" ?!,.-")) >= 2]
        return out[:4]

    def extract_analog_target(self, text: str) -> str:
        """Extract the target product for technical analog lookup."""
        s = re.sub(
            r"\b(texnik\s+)?(analog\w*|аналог\w*|o['’`]?rniga|orniga|o['’`]?xshash|oxshash|"
            r"nima\s+bor|bormi|topib\s+ber\w*|kerak|замен[ауы]|эквивалент|equivalent|qaysi\s+mos)\b",
            " ",
            text,
            flags=re.I,
        )
        return re.sub(r"\s+", " ", s).strip(" ?!,.:-")

    def classify_complexity(self, text: str, local_intent: RoutedIntent, local_matched: bool = True) -> int:
        """
        Decide routing level (0, 1, or 2):
          - 0: Local NLU / RapidFuzz / Rules handled cleanly
          - 1: Complex typos, mixed languages, long unstructured tech description
          - 2: Tender / RFP / non-standard multi-GPU / server / hard analog
        """
        s = text.strip()
        if TENDER_RE.search(s) or NONSTANDARD_RE.search(s):
            return 2
        if local_intent.intent != "other" and local_matched:
            return 0
        # Long unstructured prose with technical hints -> Level 1 extraction
        if len(s) >= 140 and len(s.splitlines()) <= 2:
            return 1
        # Mixed scripts (Cyrillic + Latin) that failed local match -> Level 1
        has_cyr = bool(re.search(r"[а-яё]", s, re.I))
        has_lat = bool(re.search(r"[a-z]", s, re.I))
        if not local_matched and ((has_cyr and has_lat) or len(s) >= 25):
            return 1
        return 0

    def route_local(
        self,
        text: str,
        usd_rate: float = 12250.0,
        has_session: bool = False,
    ) -> RoutedIntent:
        return self.ai_switch.run_local("local_nlu", self._local_intent, text, usd_rate, has_session)

    def _local_intent(self, text, usd_rate, has_session):
        s = text.strip()
        if not s:
            return RoutedIntent(intent="other", level=0, provider_used="local_nlu", model_used="local_nlu")

        want_table = bool(EXPORT_TABLE_RE.search(s))

        # 0) Export requests for active session (Zero AI!)
        if has_session and len(s.split()) <= 6:
            if EXPORT_EXCEL_RE.search(s) and not BUILD_INTENT_RE.search(s):
                return RoutedIntent(intent="export_excel", level=0, provider_used="local_nlu", model_used="local_nlu")
            if EXPORT_PDF_RE.search(s) and not BUILD_INTENT_RE.search(s):
                return RoutedIntent(intent="export_pdf", level=0, provider_used="local_nlu", model_used="local_nlu")

        # 1) "Narxsiz tashlab ber"
        if NO_PRICE_RE.search(s):
            return RoutedIntent(intent="no_price", level=0, provider_used="local_nlu", model_used="local_nlu")

        # 2) Tender / Non-standard complex requirements -> flagged for Level 2 (with local fallback)
        if TENDER_RE.search(s) or NONSTANDARD_RE.search(s):
            budget = self.extract_usd_amount(s, usd_rate, min_val=100.0)
            return RoutedIntent(
                intent="tender",
                budget_usd=budget,
                role=self.extract_role(s),
                want_table=True,
                level=2 if self.has_ai_provider() else 0,
                provider_used="local_nlu",
                model_used="local_nlu",
            )

        # 3) Technical analog request ("RTX 4060 o'rniga analog", "i5 12400f analogi")
        if ANALOG_RE.search(s) and not (has_session and len(s.split()) <= 4 and ALTERNATIVE_RE.search(s)):
            target = self.extract_analog_target(s)
            if len(target) >= 2:
                return RoutedIntent(
                    intent="analog",
                    analog_target=target,
                    want_table=want_table,
                    level=0,
                    provider_used="local_rules",
                    model_used="local_rules",
                )

        # 4) Price comparison ("RTX 5060 vs RTX 4060", "i5 12400f va Ryzen 5 5600 solishtir")
        if COMPARE_RE.search(s):
            targets = self.extract_compare_targets(s)
            if len(targets) >= 2:
                return RoutedIntent(
                    intent="compare",
                    compare_queries=targets,
                    want_table=True,
                    level=0,
                    provider_used="local_nlu",
                    model_used="local_nlu",
                )

        budget = self.extract_usd_amount(s, usd_rate, min_val=100.0)
        delta_amt = self.extract_usd_amount(s, usd_rate, min_val=20.0)
        role = self.extract_role(s)
        pref_plat = self.extract_platform_pref(s)
        with_mon, with_kb, with_ms, no_mon, no_periph = self.extract_peripherals(s)
        has_build_words = bool(BUILD_INTENT_RE.search(s))

        # 5) Stateful follow-ups when chat already has a previous build
        if has_session:
            if delta_amt is not None and not has_build_words:
                if CHEAPER_RE.search(s):
                    return RoutedIntent(
                        intent="adjust_budget",
                        budget_delta_usd=-delta_amt,
                        want_table=want_table,
                        level=0,
                        provider_used="local_nlu",
                        model_used="local_nlu",
                    )
                if STRONGER_RE.search(s) or re.search(r"(qo['’`]?sh|qosh|добав)", s, re.I):
                    return RoutedIntent(
                        intent="adjust_budget",
                        budget_delta_usd=+delta_amt,
                        want_table=want_table,
                        level=0,
                        provider_used="local_nlu",
                        model_used="local_nlu",
                    )

            if budget is None and not MODIFY_ACTION_RE.search(s):
                if CHEAPER_RE.search(s):
                    return RoutedIntent(
                        intent="alternative",
                        alternative_dir="cheaper",
                        prefer_platform=pref_plat,
                        want_table=want_table,
                        level=0,
                        provider_used="local_nlu",
                        model_used="local_nlu",
                    )
                if STRONGER_RE.search(s):
                    return RoutedIntent(
                        intent="alternative",
                        alternative_dir="stronger",
                        prefer_platform=pref_plat,
                        want_table=want_table,
                        level=0,
                        provider_used="local_nlu",
                        model_used="local_nlu",
                    )
                if ALTERNATIVE_RE.search(s) or (pref_plat and len(s.split()) <= 5):
                    return RoutedIntent(
                        intent="alternative",
                        alternative_dir="other_platform",
                        prefer_platform=pref_plat,
                        want_table=want_table,
                        level=0,
                        provider_used="local_nlu",
                        model_used="local_nlu",
                    )

            if budget is None and (MODIFY_ACTION_RE.search(s) or no_mon or (len(s.split()) <= 5 and (with_mon or with_kb or with_ms))):
                return RoutedIntent(
                    intent="modify_part",
                    with_monitor=with_mon,
                    with_keyboard=with_kb,
                    with_mouse=with_ms,
                    explicit_no_monitor=no_mon,
                    explicit_no_peripherals=no_periph,
                    modify_text=s,
                    want_table=want_table,
                    level=0,
                    provider_used="local_nlu",
                    model_used="local_nlu",
                )

        # 6) Fresh Budget PC Build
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
                want_table=want_table,
                level=0,
                provider_used="local_nlu",
                model_used="local_nlu",
            )

        return RoutedIntent(
            intent="other",
            want_table=want_table,
            level=0,
            provider_used="local_nlu",
            model_used="local_nlu",
        )

    async def route_async(
        self,
        text: str,
        usd_rate: float = 12250.0,
        has_session: bool = False,
        user_id: str = "",
        candidates: Optional[List[Dict[str, Any]]] = None,
        force_ai_level: Optional[int] = None,
    ) -> RoutedIntent:
        """
        Smart Model Router entrypoint:
          1. Always tries Level 0 local NLU first (<1ms, 0 tokens).
          2. Escalates to Level 1 ONLY for complex/ambiguous/long-prose queries or unresolved typos.
          3. Escalates to Level 2 ONLY for tender/non-standard/hard analog queries with top 5-10 candidates.
          4. Respects APIGuard limits; falls back gracefully to Level 0 if budget/quota exceeded.
        """
        local = self.route_local(text, usd_rate, has_session=has_session)

        # Level 0 resolution (majority of all traffic -> 0 tokens!)
        if force_ai_level is None and local.intent not in ("other", "tender"):
            return local

        if not self.has_ai_provider():
            local.level = 0
            if local.intent == "tender":
                local.fallback_reason = "no_ai_key_local_fallback"
            return local

        # Determine if AI escalation is genuinely warranted
        target_level = force_ai_level
        if target_level is None:
            if local.intent == "tender":
                target_level = 2
            elif len(text.strip()) >= 140 and len(text.strip().splitlines()) <= 2:
                # Long unstructured technical text -> Level 1 extraction
                target_level = 1
            elif BUILD_INTENT_RE.search(text) and re.search(r"\d{3,}", text):
                # Looks like build request that regex couldn't parse cleanly
                target_level = 1
            else:
                # Regular product search -> stay Level 0!
                return local

        # Guard check before spending ANY tokens
        if self.guard is not None:
            est_cost = 0.0
            allowed, reason = self.guard.allow_ai_call(user_id=user_id, estimated_cost_usd=est_cost)
            if not allowed:
                local.level = 0
                local.fallback_reason = reason
                return local

        llm_res = await self._call_tier_llm(
            level=target_level,
            text=text,
            usd_rate=usd_rate,
            candidates=candidates,
            is_analog=(local.intent == "analog"),
        )
        if llm_res is not None:
            return llm_res

        local.level = 0
        local.fallback_reason = "provider_unavailable_local_fallback"
        return local

    async def select_analog_with_level2(
        self,
        target_query: str,
        candidates: List[Dict[str, Any]],
        user_id: str = "",
    ) -> Optional[RoutedIntent]:
        """
        Level 2 technical analog selector.
        Sends ONLY top 5-10 locally pre-filtered candidates as ultra-compact JSON (never full catalog).
        """
        if not candidates or not self.has_ai_provider():
            return None
        if self.guard is not None:
            allowed, reason = self.guard.allow_ai_call(user_id=user_id, estimated_cost_usd=0.0)
            if not allowed:
                return RoutedIntent(
                    intent="analog",
                    analog_target=target_query,
                    level=0,
                    provider_used="local_rules",
                    model_used="local_rules",
                    fallback_reason=reason,
                )
        return await self._call_tier_llm(
            level=2,
            text=target_query,
            usd_rate=12250.0,
            candidates=candidates[:10],
            is_analog=True,
        )

    def _build_compact_prompt(
        self,
        level: int,
        text: str,
        usd_rate: float,
        candidates: Optional[List[Dict[str, Any]]] = None,
        is_analog: bool = False,
    ) -> Tuple[str, str, int]:
        """
        Context Minimizer:
          - Ultra-short system prompt (~65-115 tokens)
          - Top 5-10 candidates only (minified JSON)
          - Strict low max_tokens
          - Single call returning minified JSON only
        """
        compact_cands = ""
        if candidates:
            trimmed = [
                {
                    "id": idx + 1,
                    "n": str(c.get("name", ""))[:52],
                }
                for idx, c in enumerate(candidates[:10])
            ]
            compact_cands = "\nCands:" + json.dumps(trimmed, ensure_ascii=False, separators=(",", ":"))

        if is_analog and compact_cands:
            sys_prompt = (
                "PC hardware analog picker. Pick up to 3 closest technical analogs from Cands by socket/VRAM/tier. "
                'Return minified JSON ONLY: {"ids":[1,2],"note":"short uz reason"}'
            )
            user_msg = f"Target:{compact_prompt_text(text, max_chars=180)}{compact_cands}"
            return sys_prompt, user_msg, 140

        if level == 2:
            sys_prompt = (
                f"PC hardware tender/config parser (1USD={int(usd_rate)}UZS). Never invent prices. "
                'Return minified JSON ONLY: {"i":"tender"|"budget_build"|"extract_items"|"other",'
                '"b":num|null,"r":"gaming"|"office"|"design"|"render"|"universal",'
                '"items":["cpu ...","ram ..."],"ids":[1,2],"note":"short uz"}'
            )
            user_msg = f"Q:{compact_prompt_text(text, max_chars=820)}{compact_cands}"
            return sys_prompt, user_msg, 320

        # Level 1: Cheap/fast intent + typo/mixed-language item extractor
        sys_prompt = (
            f"UZ/RU/EN PC shop NLU (1USD={int(usd_rate)}UZS). Fix typos & extract items. "
            'Minified JSON ONLY: {"i":"budget_build"|"extract_items"|"other",'
            '"b":num|null,"r":"gaming"|"office"|"design"|"render"|"universal",'
            '"m":bool,"k":bool,"ms":bool,"items":["part1","part2"]}'
        )
        user_msg = f"Q:{compact_prompt_text(text, max_chars=460)}{compact_cands}"
        return sys_prompt, user_msg, 160

    async def _call_tier_llm(
        self,
        *,
        level: int,
        text: str,
        usd_rate: float,
        candidates: Optional[List[Dict[str, Any]]] = None,
        is_analog: bool = False,
    ) -> Optional[RoutedIntent]:
        if local_only():
            return None
        # Never forward obvious contact details or credentials to hosted NLU.
        if re.search(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|(?:\+998|\b998)[\s()-]*\d|\b(?:sk-|gsk_|AIza)[A-Za-z0-9_-]{12,}", text):
            return None
        if len(self._cooldown) > 64:
            prune_expired_monotonic(self._cooldown, max_entries=256)
        sys_prompt, user_msg, max_tokens = self._build_compact_prompt(
            level=level,
            text=text,
            usd_rate=usd_rate,
            candidates=candidates,
            is_analog=is_analog,
        )

        import asyncio
        import time
        deadline = time.monotonic() + 15
        if os.environ.get("V7_DISCOVER_FREE_MODELS") == "1":
            await self._refresh_free_models()
        chain = self._provider_chain(level)
        # Keep the existing free router as primary, use discovered variants as fallbacks.
        if self.openrouter_key:
            chain.extend(("openrouter", "https://openrouter.ai/api/v1/chat/completions", self.openrouter_key, m)
                         for m in self._free_models[:100])
        # One switch coordinates all eligible providers, not 100 simultaneous calls.
        chain = self.ai_switch.order(chain)
        team_mode = self.ai_switch.can_team(level, chain, self.ai_switch.team_enabled)
        first_result = None
        first_provider = None
        attempts = 0
        for provider, url, api_key, model in chain:
            if team_mode and first_result is not None and provider == first_provider:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or attempts >= 3:
                break
            identity = (provider, model)
            if self._cooldown.get(identity, 0) > time.monotonic():
                continue
            attempts += 1
            provider_name = f"{provider}_L{level}"
            kwargs = dict(model=model, system_prompt=sys_prompt, user_text=user_msg,
                          max_tokens=max_tokens, provider_name=provider_name,
                          level=level, is_analog=is_analog)
            try:
                if provider == "openrouter" and os.environ.get("V7_USE_LITELLM") == "1" and not self._portkey_route(url, model):
                    sdk_kwargs = dict(kwargs)
                    sdk_kwargs.pop("model")
                    call = self._call_free_litellm(model, api_key, **sdk_kwargs)
                else:
                    call = (self._call_gemini(**kwargs) if provider == "gemini" else
                            self._call_openai_compat(url=url, api_key=api_key, **kwargs))
                res = await asyncio.wait_for(call, timeout=min(6, remaining))
            except Exception:
                res = None
            self.ai_switch.record(provider_name, res is not None)
            if res is not None:
                if not team_mode:
                    return res
                if first_result is not None:
                    return self.ai_switch.combine(first_result, res)
                first_result, first_provider = res, provider
                continue
            self._cooldown[identity] = time.monotonic() + 60
        if first_result is not None:
            first_result.fallback_reason = "single_agent_only_unconfirmed"
            return first_result
        return None

    async def _call_openai_compat(
        self,
        *,
        url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        user_text: str,
        max_tokens: int,
        provider_name: str,
        level: int,
        is_analog: bool = False,
    ) -> Optional[RoutedIntent]:
        if local_only():
            return None
        try:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=6)
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            route = self._portkey_route(url, model)
            if route:
                url, portkey_headers = route
                headers.update(portkey_headers)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    headers=headers,
                    allow_redirects=False,
                    json={
                        "model": model,
                        "temperature": 0,
                        "max_tokens": max_tokens,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_text},
                        ],
                    },
                ) as resp:
                    if resp.status != 200:
                        logger.debug("Router %s HTTP %s", provider_name, resp.status)
                        return None
                    data = await resp.json()
                    content = data["choices"][0]["message"]["content"]
                    usage = data.get("usage") or {}
                    in_tok = int(usage.get("prompt_tokens") or estimate_tokens(system_prompt + user_text))
                    out_tok = int(usage.get("completion_tokens") or estimate_tokens(content))
                    return self._parse_llm_json(
                        content,
                        provider_name=provider_name,
                        model=model,
                        level=level,
                        in_tok=in_tok,
                        out_tok=out_tok,
                        is_analog=is_analog,
                    )
        except Exception as exc:
            logger.debug("Router %s skipped: %s", provider_name, type(exc).__name__)
            return None

    async def _call_gemini(
        self,
        *,
        model: str,
        system_prompt: str,
        user_text: str,
        max_tokens: int,
        provider_name: str,
        level: int,
        is_analog: bool = False,
    ) -> Optional[RoutedIntent]:
        if local_only():
            return None
        try:
            import aiohttp

            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
            prompt_all = f"{system_prompt}\n\n{user_text}"
            timeout = aiohttp.ClientTimeout(total=6)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    headers={"x-goog-api-key": self.gemini_key},
                    json={
                        "contents": [{"parts": [{"text": prompt_all}]}],
                        "generationConfig": {"temperature": 0, "maxOutputTokens": max_tokens},
                    },
                ) as resp:
                    if resp.status != 200:
                        logger.debug("Router %s HTTP %s", provider_name, resp.status)
                        return None
                    data = await resp.json()
                    content = data["candidates"][0]["content"]["parts"][0]["text"]
                    meta = data.get("usageMetadata") or {}
                    in_tok = int(meta.get("promptTokenCount") or estimate_tokens(prompt_all))
                    out_tok = int(meta.get("candidatesTokenCount") or estimate_tokens(content))
                    return self._parse_llm_json(
                        content,
                        provider_name=provider_name,
                        model=model,
                        level=level,
                        in_tok=in_tok,
                        out_tok=out_tok,
                        is_analog=is_analog,
                    )
        except Exception as exc:
            logger.debug("Router %s skipped: %s", provider_name, type(exc).__name__)
            return None

    def _parse_llm_json(
        self,
        content: str,
        *,
        provider_name: str,
        model: str,
        level: int,
        in_tok: int,
        out_tok: int,
        is_analog: bool = False,
    ) -> Optional[RoutedIntent]:
        m = re.search(r"\{[\s\S]*\}", content or "")
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except Exception:
            return None

        cost = 0.0  # Expected free inference cost, not a billing statement.

        if is_analog:
            ids = [int(x) for x in (obj.get("ids") or []) if str(x).isdigit()]
            return RoutedIntent(
                intent="analog",
                selected_ids=ids[:5],
                ai_notes=str(obj.get("note") or "")[:200],
                level=level,
                provider_used=provider_name,
                model_used=model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=cost,
            )

        intent = str(obj.get("i") or obj.get("intent") or "other")
        items = [str(x).strip() for x in (obj.get("items") or []) if str(x).strip()][:15]
        ids = [int(x) for x in (obj.get("ids") or []) if str(x).isdigit()][:10]
        role = str(obj.get("r") or obj.get("role") or "universal").lower()
        if role not in ("gaming", "office", "design", "render", "universal"):
            role = "universal"

        budget_raw = obj.get("b") if "b" in obj else obj.get("budget_usd")
        budget_f: Optional[float] = None
        if budget_raw is not None:
            try:
                budget_f = float(budget_raw)
            except (TypeError, ValueError):
                budget_f = None

        return RoutedIntent(
            intent=intent if intent in ("budget_build", "extract_items", "tender", "other") else "other",
            budget_usd=budget_f,
            role=role,
            with_monitor=bool(obj.get("m", obj.get("with_monitor", False))),
            with_keyboard=bool(obj.get("k", obj.get("with_keyboard", False))),
            with_mouse=bool(obj.get("ms", obj.get("with_mouse", False))),
            extracted_items=items,
            selected_ids=ids,
            ai_notes=str(obj.get("note") or "")[:240],
            level=level,
            provider_used=provider_name,
            model_used=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=cost,
        )


# Backward-compatibility alias for existing tests and imports
FreeAIRouter = SmartModelRouter
