"""Zero-price catalog discovery; does not perform model inference."""
from decimal import Decimal, InvalidOperation

MAX_MODELS = 100

def select_free_models(payload):
    result = []
    for item in payload.get("data", []):
        if not isinstance(item, dict):
            continue
        model = item.get("id", "")
        if not isinstance(model, str) or not model.endswith(":free") or "/" not in model:
            continue
        prices = item.get("pricing") or {}
        try:
            if not all(Decimal(str(prices[k])) == 0 for k in ("prompt", "completion")):
                continue
            if any(Decimal(str(value)) != 0 for value in prices.values() if value is not None):
                continue
        except (InvalidOperation, KeyError, ValueError, TypeError):
            continue
        arch = item.get("architecture") or {}
        if "text" not in arch.get("output_modalities", ["text"]):
            continue
        if model not in result:
            result.append(model)
        if len(result) == MAX_MODELS:
            break
    return result

async def discover_free_models():
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
        async with session.get("https://openrouter.ai/api/v1/models") as response:
            response.raise_for_status()
            return select_free_models(await response.json())

PAID_PROVIDER_DENYLIST = frozenset({
    "openai",
    "anthropic",
    "xai",
    "mistral",
    "deepseek",
    "cohere",
    "nvidia",
    "bedrock",
    "azure",
    "vertex_ai",
})

_GROQ_FREE_MODELS = frozenset({
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
    "llama-3.1-8b-instant",
    "llama-3.3-70b-versatile",
    "qwen/qwen3.8-27b",
})

_OPENAI_COMPAT_FREE_PROVIDERS = frozenset({
    "sambanova",
    "cerebras",
    "siliconflow",
    "alibaba",
    "hyperbolic",
    "vercel",
    "hetzner",
})


def is_paid_provider(provider: str) -> bool:
    """Return True if a provider is classified as paid or evaluation-only and must be blocked."""
    return str(provider or "").strip().lower() in PAID_PROVIDER_DENYLIST


def free_litellm_model(provider: str, model: str):
    """Return a LiteLLM model string ONLY for explicitly verified zero-cost routes."""
    prov = str(provider or "").strip().lower()
    mod = str(model or "").strip()
    if not prov or not mod or is_paid_provider(prov):
        return None
    if prov == "openrouter":
        if mod == "openrouter/free" or mod.endswith(":free"):
            return "openrouter/" + mod
        return None
    if prov == "groq":
        return f"groq/{mod}" if mod in _GROQ_FREE_MODELS else None
    if prov == "gemini":
        return f"gemini/{mod}" if mod.startswith("gemini-") else None
    if prov == "cloudflare":
        return f"cloudflare/{mod}" if mod.startswith("@cf/") else None
    if prov == "huggingface":
        return f"huggingface/{mod}" if "/" in mod else None
    if prov == "ollama":
        return f"ollama/{mod}"
    if prov in _OPENAI_COMPAT_FREE_PROVIDERS:
        return f"openai/{mod}"
    return None

