"""Read-only V7 provider smoke test; execute in a trusted environment with keys.
No customer data, no secrets printed. Only enabled, verified-free routes.
Usage: python -m scripts.v7_api_probe
"""
import asyncio
import json
from ai_router import SmartModelRouter, V7_PROVIDER_CATALOG

async def main():
    router = SmartModelRouter()
    results = {name: {"state":"not_enabled"} for name in V7_PROVIDER_CATALOG}
    for provider, url, key, model in router._provider_chain(1):
        kwargs = dict(model=model, system_prompt='Return JSON only: {"i":"other"}',
                      user_text="Synthetic connectivity check. Return requested JSON.",
                      max_tokens=256, provider_name=provider+"_probe", level=1)
        try:
            call = router._call_gemini(**kwargs) if provider == "gemini" else router._call_openai_compat(url=url, api_key=key, **kwargs)
            result = await asyncio.wait_for(call, timeout=10)
            results[provider] = {"state":"passed" if result is not None else "failed", "model":model}
        except Exception as exc:
            results[provider] = {"state":"failed", "error_type":type(exc).__name__, "model":model}
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if any(x["state"]=="passed" for x in results.values()) and not any(x["state"]=="failed" for x in results.values()) else 1

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
