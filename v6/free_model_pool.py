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

def free_litellm_model(provider, model):
    """Only explicitly free OpenRouter model IDs may use the optional SDK."""
    if provider == "openrouter" and (model == "openrouter/free" or model.endswith(":free")):
        return "openrouter/" + model
    return None
