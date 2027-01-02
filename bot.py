"""
AIDelcom V6 — SMART SALES PRO (24/7 Railway Service)

Environment variables:
  - TG_API_ID, TG_API_HASH, TG_SESSION (Telethon StringSession)
  - MARKUP_PERCENT (default: 10), USD_RATE (default: 12250), CURRENCY_DISPLAY (default: UZS)
  - BOT_API_KEY, PORT (default: 8080)
  - Optional AI keys (never hardcoded): GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY, OPENAI_API_KEY
  - Optional API Guard limits: USER_RATE_LIMIT_PER_MIN, USER_AI_LIMIT_PER_DAY,
    DAILY_AI_COST_LIMIT_USD, MONTHLY_AI_COST_LIMIT_USD, DAILY_AI_TOKEN_LIMIT
  - Optional R23 channel: R23_TG_CHANNEL

Live data sources (delta-synced with SHA-256 file hash & Telegram last_post_id cursor):
  1. @delcomuz Telegram channel
  2. @agecomputer Telegram channel (pinned Price of Age Computers.xlsx + incremental posts)
  3. FortPro CSVs (disk / HTTP push / Saved Messages)
  4. R23 Excel/CSV price lists (disk / HTTP push / Saved Messages / optional TG channel)
"""

from __future__ import annotations

import asyncio
import base64
import gc
import glob
import io
import logging
import os
import random
import re
import signal
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from aiohttp import web
from dotenv import load_dotenv
import json
from telethon import TelegramClient, events
from telethon.errors import AuthKeyDuplicatedError
from telethon.sessions import StringSession

from ai_router import SmartModelRouter
from antigravity_agent import AntigravityPriceAgent
from failover_lease import FailoverLeaseWatchdog
from failover_sync import FailoverStateSynchronizer
from v6.agent_hub import AIDelcomAgentHub, GITHUB_AGENT_ECOSYSTEM
from v6.ai_switch import local_only
from v6.memory_optimizer import BoundedLRUDict, ThreadSafeTTLMap, get_ram_snapshot, optimize_runtime_memory
from v6.omnigent_orchestrator import OmnigentMetaHarness
from card_renderer import render_live_product_card
from catalog import (
    CatalogStore,
    Product,
    TASHKENT_TZ,
    apply_admin_setting_command,
    diff_source_products,
    extract_iso_date,
    extract_xlsx_date,
    format_freshness_lines,
    format_int,
    match_holiday_greeting,
    match_holiday_sticker_or_media,
    merge_delcom_products,
    normalize_key,
    parse_age_xlsx,
    parse_delcom_products_json,
    parse_fortpro_csv,
    parse_r23_csv,
    parse_r23_xls_with_report,
    parse_r23_xlsx,
    parse_telegram_price_post,
    strip_supplier_artifacts,
)
from v6.google_vision_search import get_google_vision_status
from v6.smart_document import (
    extract_holiday_ocr_text,
    get_photo_vision_status,
    set_photo_vision_api_key,
)
from delcom_sync import run_incremental_delcom_sync, seconds_until_next_1900_tashkent
from v6 import daily_sales
from v6.supplier_snapshots import load_darian, newest_fortpro
from exporters import generate_excel_bytes, generate_pdf_bytes
from image_finder import CardQueueWorker, index_telegram_photos_via_telethon
from pc_builder import (
    MAX_BUDGET_USD,
    MIN_BUDGET_USD,
    PCBuildResult,
    build_pc_for_budget,
    format_customer_build,
)
from product_cards_db import ProductCardsDB
from smart_cache import APIGuard, sha256_bytes
from tg_bot_api import TelegramBotAPIRunner
from zero_token_search import ZeroTokenSearchEngine

load_dotenv()
if local_only():
    # Preserve GROQ_API_KEY ONLY for date-scoped photo vision when explicitly opted in (PHOTO_VISION_FALLBACK=1),
    # while keeping os.environ clean so all text LLM helpers remain 100% 0-token local.
    if os.environ.get("PHOTO_VISION_FALLBACK", "0").strip() == "1":
        set_photo_vision_api_key(os.environ.get("GROQ_API_KEY", ""))
    # Process-only protection for legacy helpers. The Railway secret is untouched.
    os.environ.pop("GROQ_API_KEY", None)

LOW_MEMORY_MODE = os.environ.get("LOW_MEMORY_MODE", "0").strip() == "1"
if LOW_MEMORY_MODE:
    gc.set_threshold(400, 5, 5)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("delcom-price-bot")

TG_API_ID = int(os.environ.get("TG_API_ID") or os.environ.get("TELEGRAM_API_ID") or "0")
TG_API_HASH = (os.environ.get("TG_API_HASH") or os.environ.get("TELEGRAM_API_HASH") or "").strip()
_FAILOVER_ROLE_ENV = (os.environ.get("FAILOVER_ROLE") or "primary").strip().lower()
TG_SESSION = (
    (os.environ.get("TG_SESSION_BACKUP") or os.environ.get("TG_SESSION") or "").strip()
    if _FAILOVER_ROLE_ENV == "standby"
    else (os.environ.get("TG_SESSION") or "").strip()
)
BOT_API_KEY = (os.environ.get("BOT_API_KEY") or "").strip()
R23_TG_CHANNEL = (os.environ.get("R23_TG_CHANNEL") or "").strip().lstrip("@")
PORT = int(os.environ.get("PORT", "8080"))

APP_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", "data")
BUNDLED_DATA_DIR = os.path.join(APP_ROOT_DIR, "bundled_data")
SEED_MANIFEST_PATH = os.path.join(APP_ROOT_DIR, "data_seed", "verified_images_seed.json")
R23_XLS_URL = (os.environ.get("R23_XLS_URL") or "").strip()
SYNC_INTERVAL_SECONDS = int(os.environ.get("SYNC_INTERVAL_SECONDS", "3600"))
OWNER_SILENCE_SECONDS = int(os.environ.get("OWNER_SILENCE_SECONDS", "0"))
CHAT_COOLDOWN_SECONDS = int(os.environ.get("CHAT_COOLDOWN_SECONDS", "1"))
MIN_TYPING_DELAY = float(os.environ.get("MIN_TYPING_DELAY", "0.8"))
MAX_TYPING_DELAY = float(os.environ.get("MAX_TYPING_DELAY", "1.8"))

failover_watchdog = FailoverLeaseWatchdog.from_env(session_str=TG_SESSION)

from miniapp_db import MiniAppStorage
from miniapp_routes import MiniAppContext, register_miniapp_routes
from v6 import __product_name__, __version__
from v6.admin_routes import register_v6_routes
from v6.chat_controls import PersonalChatControls, is_chat_command
from v6.engine import AIDelcomV6Engine
from v6.smart_memory import DISCOUNT_ASK_RE, serialize_build, serialize_custom_list

BOOT_TIME_UTC = datetime.now(timezone.utc)
_BUILD_INFO_CACHE: Optional[Dict[str, str]] = None


def _run_git_cmd(args: List[str]) -> str:
    try:
        out = subprocess.check_output(
            ["git", *args],
            cwd=APP_ROOT_DIR,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return out.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def get_build_info(force_refresh: bool = False) -> Dict[str, str]:
    """Return real runtime version, commit SHA, branch, and deploy timestamp automatically."""
    global _BUILD_INFO_CACHE
    if _BUILD_INFO_CACHE is not None and not force_refresh:
        return dict(_BUILD_INFO_CACHE)

    commit_sha = ""
    for env_key in (
        "RAILWAY_GIT_COMMIT_SHA",
        "BUILD_COMMIT_SHA",
        "GIT_COMMIT_SHA",
        "COMMIT_SHA",
        "SOURCE_COMMIT",
    ):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            commit_sha = val
            break
    if not commit_sha:
        commit_sha = _run_git_cmd(["rev-parse", "HEAD"])
    commit_short = commit_sha[:7] if commit_sha else "local"

    branch = (
        (os.environ.get("RAILWAY_GIT_BRANCH") or "").strip()
        or (os.environ.get("BUILD_GIT_BRANCH") or "").strip()
        or _run_git_cmd(["rev-parse", "--abbrev-ref", "HEAD"])
        or "main"
    )
    deployment_id = (
        (os.environ.get("RAILWAY_DEPLOYMENT_ID") or "").strip()
        or (os.environ.get("BUILD_DEPLOYMENT_ID") or "").strip()
    )

    deployed_utc_str = (
        (os.environ.get("DEPLOYED_AT") or "").strip()
        or (os.environ.get("BUILD_TIMESTAMP") or "").strip()
    )
    if not deployed_utc_str:
        ts_file = os.path.join(APP_ROOT_DIR, ".build_timestamp")
        if os.path.exists(ts_file):
            try:
                with open(ts_file, "r", encoding="utf-8") as f:
                    deployed_utc_str = f.read().strip()
            except Exception:
                deployed_utc_str = ""
    if not deployed_utc_str:
        deployed_utc_str = BOOT_TIME_UTC.strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        dt_dep = datetime.fromisoformat(deployed_utc_str.replace("Z", "+00:00"))
        if dt_dep.tzinfo is None:
            dt_dep = dt_dep.replace(tzinfo=timezone.utc)
        deployed_uzt = dt_dep.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M UZT")
    except Exception:
        deployed_uzt = BOOT_TIME_UTC.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M UZT")

    info = {
        "version": __version__,
        "major": f"V{__version__.split('.')[0]}",
        "product_name": __product_name__,
        "commit_sha": commit_sha or "local",
        "commit_short": commit_short,
        "branch": branch,
        "deployment_id": deployment_id[:8] if deployment_id else "",
        "deployed_at_utc": deployed_utc_str,
        "deployed_at_uzt": deployed_uzt,
        "booted_at_utc": BOOT_TIME_UTC.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    _BUILD_INFO_CACHE = info
    return dict(info)


store = CatalogStore(state_path=os.path.join(DATA_DIR, "state.json"))
cards_db = ProductCardsDB(
    db_path=os.path.join(DATA_DIR, "product_cards.db"),
    cards_dir=os.path.join(DATA_DIR, "cards"),
)
api_guard = APIGuard(store.cache_store)
ai_router = SmartModelRouter(guard=api_guard)
antigravity_agent = AntigravityPriceAgent.from_env(store=store)
store.local_router = ai_router
zero_search = ZeroTokenSearchEngine(
    store=store,
    cards_db=cards_db,
    public_base_url=(os.environ.get("PUBLIC_BASE_URL") or "https://delcom-ai-agent-production.up.railway.app").rstrip("/"),
)
card_worker: Optional[CardQueueWorker] = None
tg_bot_runner: Optional[TelegramBotAPIRunner] = None
v6_engine = AIDelcomV6Engine(store, data_dir=DATA_DIR, ai_switch=ai_router.ai_switch)
v6_engine.photo_cards = cards_db
agent_hub = AIDelcomAgentHub(
    store=store,
    v6_engine=v6_engine,
    ai_router=ai_router,
    antigravity_agent=antigravity_agent,
    public_base_url=(os.environ.get("PUBLIC_BASE_URL") or "https://delcom-ai-agent-production.up.railway.app").rstrip("/"),
)
omnigent_harness = OmnigentMetaHarness(
    agent_hub=agent_hub,
    ai_router=ai_router,
    external_registry=agent_hub.external_hub,
)
agent_hub.omnigent = omnigent_harness
_catalog_sync_lock = asyncio.Lock()
last_owner_reply = ThreadSafeTTLMap(maxsize=2000, ttl_seconds=7200.0)
last_bot_reply = ThreadSafeTTLMap(maxsize=2000, ttl_seconds=7200.0)
tg_connected = False
tg_user_name = ""
active_miniapp_ctx = None

# Bulletproof anti-echo guard for Saved Messages (prevents bot from ever replying to its own messages)
_SAVED_BOT_SENT_IDS: set[int] = set()
_SAVED_BOT_SENT_TEXTS: Dict[str, float] = {}
_BOT_GENERATED_PREFIXES = (
    "🤖 ", "🔐 ", "🧪 ", "📊 ", "🖼 ", "🧠 ", "🔔 ", "🚨 ",
    "👤 Mijoz:", "Assalomu alaykum!", "🔍 «", "🛒 Buyurtma",
    "📋 ", "🔄 ", "📤 ", "⏳ ", "✅ ", "⏸️ ", "❌ ", "ℹ️ ", "⚠️ ",
    "📄 ", "⚖️ ", "Komplektdagi mahsulotlar",
)

# Live Telegram reply & delivery telemetry exposed in /health
telegram_reply_stats: Dict[str, Any] = {
    "dm_listener_active": False,
    "saved_messages_listener_active": False,
    "replies_sent": 0,
    "replies_failed": 0,
    "saved_replies_sent": 0,
    "dm_replies_sent": 0,
    "last_reply_at": "",
    "last_reply_chat_type": "",
    "last_reply_ok": None,
    "last_reply_error": "",
    "last_probe_ok": None,
    "last_probe_at": "",
    "last_probe_msg_id": None,
}
_LAST_HEALTH_TG_PROBE_TS: float = 0.0


def _saved_text_sig(text: str) -> str:
    norm = re.sub(r"\s+", " ", str(text or "").strip())
    return sha256_bytes(norm.encode("utf-8"))[:24]


def _remember_saved_bot_text(text: str) -> None:
    if not text:
        return
    now = time.time()
    _SAVED_BOT_SENT_TEXTS[_saved_text_sig(text)] = now
    if len(_SAVED_BOT_SENT_TEXTS) > 300:
        cutoff = now - 90.0
        for k in [k for k, ts in _SAVED_BOT_SENT_TEXTS.items() if ts < cutoff]:
            _SAVED_BOT_SENT_TEXTS.pop(k, None)


def _remember_saved_bot_msg(msg: Any) -> None:
    mid = getattr(msg, "id", None)
    if mid is not None:
        _SAVED_BOT_SENT_IDS.add(int(mid))
        if len(_SAVED_BOT_SENT_IDS) > 500:
            oldest = sorted(_SAVED_BOT_SENT_IDS)[:200]
            for oid in oldest:
                _SAVED_BOT_SENT_IDS.discard(oid)


def is_saved_bot_echo(msg_id: Optional[int], text: str) -> bool:
    """Return True if a Saved Messages outgoing event was produced by the bot itself."""
    if msg_id is not None and int(msg_id) in _SAVED_BOT_SENT_IDS:
        return True
    s = str(text or "").strip()
    if not s:
        return False
    sig = _saved_text_sig(s)
    ts = _SAVED_BOT_SENT_TEXTS.get(sig)
    if ts is not None and (time.time() - ts) <= 90.0:
        return True
    if any(s.startswith(pref) for pref in _BOT_GENERATED_PREFIXES):
        return True
    if "\n• Asosiy texnik parametrlar:" in s or s.rstrip().endswith("\nDELCOM"):
        return True
    return False


def _record_tg_reply(chat_type: str, ok: bool, error: str = "") -> None:
    telegram_reply_stats["last_reply_at"] = utc_now_str()
    telegram_reply_stats["last_reply_chat_type"] = chat_type
    telegram_reply_stats["last_reply_ok"] = ok
    if ok:
        telegram_reply_stats["replies_sent"] = int(telegram_reply_stats.get("replies_sent", 0)) + 1
        if chat_type == "saved_messages":
            telegram_reply_stats["saved_replies_sent"] = int(telegram_reply_stats.get("saved_replies_sent", 0)) + 1
        else:
            telegram_reply_stats["dm_replies_sent"] = int(telegram_reply_stats.get("dm_replies_sent", 0)) + 1
        telegram_reply_stats["last_reply_error"] = ""
    else:
        telegram_reply_stats["replies_failed"] = int(telegram_reply_stats.get("replies_failed", 0)) + 1
        telegram_reply_stats["last_reply_error"] = str(error or "")[:240]


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _age_meta_path() -> str:
    return os.path.join(DATA_DIR, "age_meta.json")


def _load_age_meta() -> Dict[str, Any]:
    path = _age_meta_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _save_age_meta(
    file_date: str,
    filename: str = "age_latest.xlsx",
    file_hash: str = "",
    msg_id: int = 0,
    doc_sig: str = "",
) -> None:
    iso = extract_iso_date(file_date)
    if not iso:
        return
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        prev = _load_age_meta()
        with open(_age_meta_path(), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "date": iso,
                    "filename": filename or prev.get("filename", "age_latest.xlsx"),
                    "file_hash": file_hash or prev.get("file_hash", ""),
                    "msg_id": int(msg_id or prev.get("msg_id") or 0),
                    "doc_sig": doc_sig or prev.get("doc_sig", ""),
                    "updated_at": utc_now_str(),
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
    except Exception as exc:
        logger.debug("Could not persist age_meta.json: %s", exc)


def _backfill_age_xlsx_date(
    resolved_date: str,
    filename: str = "age_latest.xlsx",
    file_hash: str = "",
    msg_id: int = 0,
    doc_sig: str = "",
) -> bool:
    """Update missing/invalid dates on in-memory age_xlsx products without re-downloading or losing items."""
    iso = extract_iso_date(resolved_date)
    if not iso:
        return False
    items = store.by_source.get("age_xlsx") or []
    if not items:
        return False
    changed = False
    for p in items:
        if extract_iso_date(p.date) != iso:
            p.date = iso
            changed = True
    _save_age_meta(iso, filename=filename, file_hash=file_hash, msg_id=msg_id, doc_sig=doc_sig)
    if changed:
        store.save_state()
        logger.info("Updated Age Excel date to %s for %d products", iso, len(items))
    return changed


_VOICE_AUDIO_EXTS = (".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".webm", ".flac")


def _extract_telethon_voice_filename(event: Any) -> Optional[str]:
    """
    Detect Telegram voice notes (OGG/OPUS), audio messages, or audio documents on Telethon events.
    Returns a clean filename (e.g. 'voice.ogg') or None if the event is not voice/audio.
    """
    if getattr(event, "voice", None):
        return "voice.ogg"
    if getattr(event, "audio", None):
        fobj = getattr(event, "file", None)
        fname = str(getattr(fobj, "name", "") or "").strip()
        if fname:
            return fname
        ext = str(getattr(fobj, "ext", "") or ".ogg").strip()
        return f"audio{ext if ext.startswith('.') else '.' + ext}"
    doc = getattr(event, "document", None)
    if doc is not None:
        mime = str(getattr(doc, "mime_type", "") or "").lower()
        fobj = getattr(event, "file", None)
        fname = str(getattr(fobj, "name", "") or "").strip()
        low_name = fname.lower()
        if mime.startswith("audio/") or any(low_name.endswith(e) for e in _VOICE_AUDIO_EXTS):
            return fname or "voice.ogg"
    return None


def format_bot_status_text() -> str:
    """Build real-time .bot status output with automatic version, commit ID, deploy date, and V6 health."""
    binfo = get_build_info()
    c = store.counts()
    prof = store.get_profit_summary()
    mon = store.cache_store.get_monitoring_report(
        daily_cost_limit_usd=api_guard.daily_cost_limit_usd,
        monthly_cost_limit_usd=api_guard.monthly_cost_limit_usd,
    )
    ai_stats = v6_engine.zero_token.get_usage_stats()
    v6_h = v6_engine.healing.health_report(
        tg_connected=tg_connected,
        catalog_counts=c,
        ai_status=ai_stats["limits"],
    )
    crm_kpis = v6_engine.crm.dashboard_kpis()
    demand_sum = v6_engine.demand.get_summary()
    vst = v6_engine.voice.status()
    v_label = ", ".join(vst.get("backends") or []) or "Tayyor emas"

    return (
        f"🤖 {binfo['product_name']} (v{binfo['version']})\n"
        f"🔖 Commit: {binfo['commit_short']} ({binfo['branch']}) | Deploy: {binfo['deployed_at_uzt']}\n"
        f"⚡ Avto-javob: {'YOQILGAN ✅' if store.auto_reply_enabled else 'OCHIRILGAN ⏸️'} | "
        f"🔐 Admin hisobot: {'YOQILGAN ✅' if store.admin_notify_enabled else 'OCHIRILGAN ⏸️'} | "
        f"🚫 O'chirilgan chatlar: {len(store.disabled_chats)}\n"
        "💬 Shaxsiy chatlarni boshqarish uchun `/chats` yozing.\n"
        f"🎙 Smart Voice: {'FAOL ✅' if vst.get('ready') else 'SOZLANMAGAN ⚠️'} ({v_label})\n"
        f"🧠 Router: {mon['non_ai_pct']}% AI'siz | Cache: {mon['cache_hit_rate_pct']}% | Tejash: {mon['token_savings_pct']}%\n"
        f"📊 Jami baza: {c['total']} ta mahsulot\n"
        f"{format_freshness_lines(store)}\n"
        f"💰 Ustama: {store.margin_summary_str()} | 💵 USD: {format_int(store.usd_rate)} so'm | 💱 {store.currency_display}\n"
        f"📈 Bugungi takliflar: {prof['quotes_count']} ta (potensial foyda: {format_int(prof['profit_uzs'])} so'm)\n"
        f"🚀 {binfo['major']} Tizim: Zero-Token {ai_stats['today_zero_token_pct']}% ({ai_stats['today_tokens']} tok) | "
        f"CRM: {crm_kpis['total_customers']} mijoz | Talab: {demand_sum['open_count']} | "
        f"Health: {v6_h['status']} ({v6_h['memory_rss_mb']} MB, {v6_h['backups_count']} backup)"
    )


def sync_cards_incremental(res: Optional[Dict[str, int]] = None) -> Dict[str, int]:
    """Incrementally sync new products, re-audit changed categories/specs, and rebuild invalidated cards."""
    if res is None:
        res = cards_db.sync_from_catalog(store)
    zero_search.invalidate_index()
    if res.get("categories_fixed", 0) > 0 or res.get("cards_invalidated", 0) > 0:
        try:
            store.cache_store.invalidate_catalog_cache(reason="category_spec_reaudit")
        except Exception:
            pass
    if card_worker is not None and (res.get("new_queued", 0) > 0 or res.get("cards_invalidated", 0) > 0):
        card_worker.trigger_now()
    logger.info(
        "V5 Cards incremental sync: unique=%d new_queued=%d updated=%d categories_fixed=%d cards_invalidated=%d",
        res["unique_total"],
        res["new_queued"],
        res["updated"],
        res.get("categories_fixed", 0),
        res.get("cards_invalidated", 0),
    )
    return res


def _catalog_reply_cards(reply, count):
    """Resolve only exact, unambiguous catalog titles in customer display order."""
    if not 1 <= count <= 6:
        return []
    lines = reply.splitlines()
    titles = []
    for line in lines:
        prefix = "• " if count == 1 else f"{len(titles) + 1}. "
        if line.startswith(prefix):
            titles.append(line[len(prefix):].strip())
    if len(titles) != count or len(set(titles)) != count:
        return []
    wanted = set(titles)
    cards_by_title: Dict[str, Dict[str, Any]] = {}
    for item in store.fresh_products():
        title = strip_supplier_artifacts(item.name).strip()
        if title not in wanted:
            continue
        card = cards_db.get_for_product(item)
        if not card or not card.get("in_stock"):
            continue
        prev = cards_by_title.get(title)
        if prev is not None and prev.get("product_id") != card.get("product_id"):
            return []
        if prev is None or (card.get("is_ready_verified") and not prev.get("is_ready_verified")):
            cards_by_title[title] = card
    if len(cards_by_title) != count:
        return []
    return [cards_by_title[t] for t in titles]


async def send_telethon_product_card(
    client: TelegramClient,
    chat_id: int,
    product: Dict[str, Any],
    caption: str,
    reply_to: Optional[int] = None,
    include_price_in_image: bool = False,
    remember_saved: bool = False,
) -> bool:
    """Send a verified DELCOM portrait card using the current catalog price and stock."""
    if not failover_watchdog.can_act():
        logger.warning("Blocked send_telethon_product_card (fail-closed lease inactive)")
        return False
    pid = str(product["product_id"])
    fresh = cards_db.get_by_id(pid)

    if remember_saved:
        _remember_saved_bot_text(caption)

    if not fresh or not fresh.get("is_ready_verified"):
        sent_txt = await client.send_message(chat_id, caption, reply_to=reply_to)
        if remember_saved:
            _remember_saved_bot_msg(sent_txt)
        return False

    try:
        priced_bytes = await asyncio.to_thread(
            render_live_product_card, fresh, int(fresh.get("price_uzs") or 0)
        )
        bio = io.BytesIO(priced_bytes)
        bio.name = f"{pid}_live.jpg"
        sent_pr = await client.send_file(chat_id, bio, caption=caption[:1000], reply_to=reply_to)
        if remember_saved:
            _remember_saved_bot_msg(sent_pr)
        return True
    except Exception as exc:
        logger.warning("Live card unavailable for %s: %s", pid, exc)
        sent_txt = await client.send_message(chat_id, caption, reply_to=reply_to)
        if remember_saved:
            _remember_saved_bot_msg(sent_txt)
        return False


def _serialize_products(items: List[Product]) -> List[Dict[str, Any]]:
    return [
        {
            "sku": p.sku,
            "name": p.name,
            "brand": p.brand,
            "model": p.model,
            "params": p.params,
            "price": p.price,
            "currency": p.currency,
            "stock": p.stock,
            "source": p.source,
            "price_type": p.price_type,
            "date": p.date,
            "source_url": p.source_url,
        }
        for p in items
    ]


def _deserialize_products(rows: List[Dict[str, Any]]) -> List[Product]:
    out: List[Product] = []
    for r in rows or []:
        try:
            out.append(
                Product(
                    sku=str(r.get("sku", "")),
                    name=str(r.get("name", "")),
                    brand=str(r.get("brand", "")),
                    model=str(r.get("model", "")),
                    params=str(r.get("params", "")),
                    price=float(r.get("price", 0)),
                    currency=str(r.get("currency", "USD")),
                    stock=str(r.get("stock", "Bor")),
                    source=str(r.get("source", "")),
                    price_type=str(r.get("price_type", "")),
                    date=str(r.get("date", "")),
                    source_url=str(r.get("source_url", "")),
                )
            )
        except Exception:
            continue
    return out


def load_unidis():
    """Read the private USD cash price snapshot; no supplier costs in git."""
    import gzip
    import math

    encoded = os.getenv("UNIDIS_PRICE_GZ_1", "") + os.getenv("UNIDIS_PRICE_GZ_2", "")
    if not encoded:
        return
    try:
        data = json.loads(gzip.decompress(base64.b64decode(encoded, validate=True)))
        date = data["date"]
        age = (datetime.now(TASHKENT_TZ).date() - datetime.strptime(date, "%Y-%m-%d").date()).days
        if not 0 <= age <= store.stale_max_days:
            if store.by_source.get("unidis"):
                store.set_source_products("unidis", [], utc_now_str())
            logger.warning("Unidis snapshot outside freshness window")
            return
        if store.by_source.get("unidis"):
            return
        items = []
        seen = set()
        for sku, name, brand, model, params, usd in data["items"]:
            if not sku or sku in seen or not name.strip() or not math.isfinite(usd) or usd <= 0:
                raise ValueError("Invalid Unidis row")
            seen.add(sku)
            items.append(Product(
                sku=sku, name=name, brand=brand, model=model, params=params,
                price=usd, currency="USD", stock="Aniqlashtiriladi",
                source="Unidis", price_type="cash", date=date, source_url="",
            ))
        if not items:
            raise ValueError("Empty Unidis list")
        store.set_source_products("unidis", items, utc_now_str())
        logger.info("Unidis loaded: %d USD products dated %s", len(items), date)
    except Exception as exc:
        logger.error("Unidis import failed: %s", type(exc).__name__)


def load_fortpro_from_disk(force: bool = False) -> int:
    os.makedirs(DATA_DIR, exist_ok=True)
    csv_files = sorted(glob.glob(os.path.join(DATA_DIR, "fortpro_*.csv")))

    raw_blobs: List[bytes] = []
    for path in csv_files:
        try:
            with open(path, "rb") as f:
                raw_blobs.append(f.read())
        except Exception as exc:
            logger.error("Failed reading FortPro CSV %s: %s", path, exc)

    raw_blobs = newest_fortpro(raw_blobs)
    if not raw_blobs:
        return len(store.by_source.get("fortpro", []))
    combined_hash = sha256_bytes(b"||".join(raw_blobs))
    prev_state = store.cache_store.get_sync_state("fortpro")
    if not force and prev_state.get("file_hash") == combined_hash and store.by_source.get("fortpro"):
        logger.info("FortPro CSV unchanged (hash=%s), skipping re-parse", combined_hash[:10])
        return len(store.by_source["fortpro"])

    items: List[Product] = []
    seen = set()
    for blob in raw_blobs:
        try:
            for prod in parse_fortpro_csv(blob):
                k = normalize_key(f"{prod.name}|{prod.currency}")
                if k not in seen:
                    seen.add(k)
                    items.append(prod)
        except Exception as exc:
            logger.error("Failed parsing FortPro CSV: %s", exc)
    delta = store.set_source_products("fortpro", items, utc_now_str(), file_hash=combined_hash)
    logger.info("Loaded %d FortPro products, dates=%s (%s)", len(items), sorted({p.date for p in items}), delta)
    return len(items)


def load_age_fallback_from_disk(force: bool = False) -> int:
    meta = _load_age_meta()
    for fname in ("age_latest.xlsx", "age_fallback.xlsx"):
        path = os.path.join(DATA_DIR, fname)
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    raw = f.read()
                fhash = sha256_bytes(raw)
                meta_date = extract_iso_date(str(meta.get("date") or "")) if (
                    not meta.get("file_hash") or meta.get("file_hash") == fhash
                ) else ""
                mtime_date = datetime.fromtimestamp(os.path.getmtime(path), tz=TASHKENT_TZ).strftime("%Y-%m-%d")
                resolved_dt = meta_date or extract_xlsx_date(raw) or mtime_date

                prev_state = store.cache_store.get_sync_state("age_xlsx")
                if not force and prev_state.get("file_hash") == fhash and store.by_source.get("age_xlsx"):
                    cur_fresh = store.freshness_report().get("age_xlsx", {})
                    if cur_fresh.get("latest_date") in ("", "nomaʼlum", None) and resolved_dt:
                        _backfill_age_xlsx_date(resolved_dt, filename=fname, file_hash=fhash)
                    logger.info("Age Excel %s unchanged (hash=%s, date=%s), skipping re-parse", fname, fhash[:10], resolved_dt)
                    return len(store.by_source["age_xlsx"])
                items = parse_age_xlsx(raw, file_date=resolved_dt)
                if items:
                    delta = store.set_source_products("age_xlsx", items, utc_now_str(), file_hash=fhash)
                    _save_age_meta(resolved_dt, filename=fname, file_hash=fhash)
                    logger.info("Loaded %d Age Computers products from %s (date=%s, %s)", len(items), fname, resolved_dt, delta)
                    return len(items)
            except Exception as exc:
                logger.error("Failed parsing Age Excel %s: %s", path, exc)
    return 0


def ingest_r23_bytes(raw_bytes: bytes, filename: str = "r23_latest.xls", persist: bool = True) -> Dict[str, object]:
    """
    Parse an R23 .xls / .xlsx / .csv price list with SHA-256 deduplication,
    compute diff against current R23 inventory, persist to DATA_DIR, and hot-reload caches.
    """
    fhash = sha256_bytes(raw_bytes)
    prev_state = store.cache_store.get_sync_state("r23")
    if prev_state.get("file_hash") == fhash and store.by_source.get("r23"):
        logger.info("R23 file %s unchanged (hash=%s), skipping re-parse", filename, fhash[:10])
        return {
            "ok": True,
            "skipped_duplicate": True,
            "r23_count": len(store.by_source["r23"]),
            "report": store.r23_last_report or {"loaded_count": len(store.by_source["r23"]), "detected_date": ""},
            "diff": {"added": 0, "updated": 0, "unchanged": len(store.by_source["r23"]), "removed": 0, "total": len(store.by_source["r23"])},
            "counts": store.counts(),
        }

    prev_items = list(store.by_source.get("r23", []))
    fn_low = str(filename or "").lower()
    if fn_low.endswith(".xlsx"):
        items = parse_r23_xlsx(raw_bytes)
        report = {"loaded_count": len(items), "in_stock_count": len(items), "skipped_no_price": 0, "detected_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "errors": []}
    elif fn_low.endswith(".csv"):
        items = parse_r23_csv(raw_bytes)
        report = {"loaded_count": len(items), "in_stock_count": len(items), "skipped_no_price": 0, "detected_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "errors": []}
    else:
        items, report = parse_r23_xls_with_report(raw_bytes, filename=filename)
    diff = diff_source_products(prev_items, items)

    if items:
        if persist:
            os.makedirs(DATA_DIR, exist_ok=True)
            ext = ".xlsx" if fn_low.endswith(".xlsx") else (".csv" if fn_low.endswith(".csv") else ".xls")
            with open(os.path.join(DATA_DIR, f"r23_latest{ext}"), "wb") as f:
                f.write(raw_bytes)
            with open(os.path.join(DATA_DIR, "r23_meta.json"), "w", encoding="utf-8") as mf:
                json.dump(
                    {
                        "filename": filename,
                        "detected_date": report.get("detected_date", ""),
                        "file_hash": fhash,
                        "updated_at": utc_now_str(),
                    },
                    mf,
                    ensure_ascii=False,
                    indent=2,
                )
        store.set_source_products("r23", items, utc_now_str(), file_hash=fhash)
        store.r23_last_report = {**report, "diff": diff}
        if active_miniapp_ctx is not None:
            active_miniapp_ctx.bump_version()
        logger.info(
            "Loaded %d R23 products from %s (added=%d, updated=%d, removed=%d, skipped_no_price=%d)",
            len(items),
            filename,
            diff["added"],
            diff["updated"],
            diff["removed"],
            report.get("skipped_no_price", 0),
        )
    else:
        logger.warning("R23 import produced 0 valid products from %s: %s", filename, report.get("errors"))

    return {
        "ok": bool(items),
        "r23_count": len(items),
        "report": report,
        "diff": diff,
        "counts": store.counts(),
    }


def load_r23_from_disk() -> int:
    """Load latest R23 .xls/.xlsx/.csv from DATA_DIR (or seed from bundled_data on first boot)."""
    os.makedirs(DATA_DIR, exist_ok=True)
    target_path = os.path.join(DATA_DIR, "r23_latest.xls")
    meta_path = os.path.join(DATA_DIR, "r23_meta.json")
    chosen_path = ""
    chosen_filename = ""

    # Check all R23 candidate files (.xls, r23*.xlsx, r23*.csv) sorted newest first
    disk_candidates = list(
        dict.fromkeys(
            glob.glob(os.path.join(DATA_DIR, "*.xls"))
            + glob.glob(os.path.join(DATA_DIR, "r23*.xlsx"))
            + glob.glob(os.path.join(DATA_DIR, "r23*.csv"))
        )
    )
    xls_candidates = sorted(disk_candidates, key=lambda p: os.path.getmtime(p), reverse=True)
    if xls_candidates:
        chosen_path = xls_candidates[0]
        chosen_filename = os.path.basename(chosen_path)
        if os.path.basename(chosen_path).startswith("r23_latest.") and os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as mf:
                    meta = json.load(mf)
                if meta.get("filename"):
                    chosen_filename = str(meta["filename"])
            except Exception:
                pass
    else:
        # Seed baseline R23 file from bundled_data on fresh deployment volume
        bundled_xls = sorted(glob.glob(os.path.join(BUNDLED_DATA_DIR, "r23_*.xls")))
        if bundled_xls:
            chosen_path = bundled_xls[-1]
            chosen_filename = os.path.basename(chosen_path)
            try:
                with open(chosen_path, "rb") as src, open(target_path, "wb") as dst:
                    dst.write(src.read())
                with open(meta_path, "w", encoding="utf-8") as mf:
                    json.dump(
                        {
                            "filename": chosen_filename,
                            "updated_at": utc_now_str(),
                        },
                        mf,
                        ensure_ascii=False,
                        indent=2,
                    )
                chosen_path = target_path
            except Exception as exc:
                logger.warning("Could not copy bundled R23 XLS to DATA_DIR: %s", exc)

    if not chosen_path or not os.path.exists(chosen_path):
        return 0

    try:
        with open(chosen_path, "rb") as f:
            raw = f.read()
        res = ingest_r23_bytes(raw, filename=chosen_filename, persist=False)
        return int(res.get("r23_count", 0))
    except Exception as exc:
        logger.error("Failed loading R23 XLS %s: %s", chosen_path, exc)
        return 0


def load_delcom_json_from_disk() -> List[Product]:
    """Load full 6-month Delcom_Products.json catalog (DATA_DIR first, bundled_data fallback)."""
    candidates = [
        os.path.join(DATA_DIR, "Delcom_Products.json"),
        os.path.join(BUNDLED_DATA_DIR, "Delcom_Products.json"),
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    items = parse_delcom_products_json(f.read())
                if items:
                    existing = store.by_source.get("delcom", [])
                    merged = merge_delcom_products(existing, items)
                    store.set_source_products("delcom", merged, utc_now_str())
                    logger.info("Loaded %d Delcom products from %s (merged total: %d)", len(items), path, len(merged))
                    return items
            except Exception as exc:
                logger.error("Failed parsing Delcom_Products.json %s: %s", path, exc)
    return []


async def sync_telegram_channel_posts(
    client: TelegramClient,
    channel: str,
    source_name: str,
    store_key: str,
    limit: int = 200,
) -> int:
    """
    Incremental Telegram channel sync:
      - Saves last checked post ID in SQLite (sync_state.last_post_id).
      - Fetches new posts (min_id=last_post_id) AND checks the latest 25 posts for edited prices!
      - Zero AI calls; never re-analyzes images or unchanged posts.
    """
    prev_state = store.cache_store.get_sync_state(store_key)
    last_post_id = int(prev_state.get("last_post_id") or 0)
    cached_items = _deserialize_products(prev_state.get("last_items") or [])

    # Restore cached items into memory on cold restart before incremental delta fetch
    if cached_items and not store.by_source.get(store_key):
        store.by_source[store_key] = cached_items

    existing_by_key: Dict[str, Product] = {normalize_key(p.name): p for p in store.by_source.get(store_key, [])}
    highest_id = last_post_id
    new_posts_count = 0
    edited_updates = 0

    try:
        iter_kwargs: Dict[str, Any] = {"limit": limit}
        if last_post_id > 0 and existing_by_key:
            iter_kwargs["min_id"] = last_post_id

        new_items: List[Product] = []
        seen_ids: set[int] = set()
        async for msg in client.iter_messages(channel, **iter_kwargs):
            if msg.id:
                seen_ids.add(int(msg.id))
                if msg.id > highest_id:
                    highest_id = int(msg.id)
            text = (msg.message or "").strip()
            if not text:
                continue
            dt = msg.date.strftime("%Y-%m-%d") if msg.date else ""
            prod = parse_telegram_price_post(text, msg.id, dt, source_name, channel)
            if not prod:
                continue
            new_items.append(prod)
            new_posts_count += 1

        # Also check the latest 25 messages for edited prices (catches in-place price updates!)
        if last_post_id > 0 and existing_by_key:
            async for msg in client.iter_messages(channel, limit=25):
                if not msg.id or int(msg.id) in seen_ids:
                    continue
                if not getattr(msg, "edit_date", None):
                    continue
                text = (msg.message or "").strip()
                if not text:
                    continue
                dt = (msg.edit_date or msg.date).strftime("%Y-%m-%d") if (msg.edit_date or msg.date) else ""
                prod = parse_telegram_price_post(text, msg.id, dt, source_name, channel)
                if not prod:
                    continue
                k = normalize_key(prod.name)
                old_p = existing_by_key.get(k)
                if old_p is None or abs(old_p.price - prod.price) > 0.01 or old_p.date != prod.date:
                    new_items.append(prod)
                    edited_updates += 1

        if new_items or not existing_by_key:
            merged: Dict[str, Product] = {}
            # Newer / edited posts take priority over older cached posts
            for prod in new_items:
                k = normalize_key(prod.name)
                if k not in merged:
                    merged[k] = prod
            for k, old_p in existing_by_key.items():
                if k not in merged:
                    merged[k] = old_p
            final_items = list(merged.values())[:500]
            if store_key == "delcom":
                json_items = load_delcom_json_from_disk()
                final_items = merge_delcom_products(final_items, json_items)
            delta = store.set_source_products(
                store_key,
                final_items,
                utc_now_str(),
                last_post_id=highest_id,
            )
            store.cache_store.save_sync_state(
                store_key,
                last_post_id=highest_id,
                last_items=_serialize_products(final_items),
            )
            logger.info(
                "Incremental sync @%s: %d new, %d edited priced posts (last_post_id=%d -> %d, total=%d, delta=%s)",
                channel, new_posts_count, edited_updates, last_post_id, highest_id, len(final_items), delta,
            )
        else:
            store.last_sync[store_key] = utc_now_str()
            if highest_id > last_post_id:
                store.cache_store.save_sync_state(store_key, last_post_id=highest_id)
            logger.info("Incremental sync @%s: 0 new/edited priced posts (cursor=%d)", channel, highest_id)
    except Exception as exc:
        logger.error("Failed syncing @%s: %s", channel, exc)
    return len(store.by_source.get(store_key, []))


async def sync_age_pinned_excel(client: TelegramClient, force: bool = False) -> int:
    """
    Download the NEWEST .xlsx price list from @agecomputer across:
      1. ALL pinned messages (InputMessagesFilterPinned + InputMessagePinned)
      2. Latest 120 channel messages (so newer unpinned price lists are NEVER missed!)
    Detects in-place edited pinned Excel files via composite doc_sig (msg_id:doc_id:edit_ts)
    and SHA-256 content deduplication.
    """
    try:
        from telethon.tl.types import InputMessagePinned, InputMessagesFilterPinned

        candidates: List[Any] = []
        seen_cids: set[int] = set()

        def _is_age_excel(msg: Any) -> bool:
            if not msg or not getattr(msg, "document", None) or not getattr(msg, "file", None):
                return False
            fn = str(getattr(msg.file, "name", "") or "").lower()
            return fn.endswith(".xlsx") or fn.endswith(".xls")

        # 1) Check all pinned messages (handles multiple pinned messages)
        try:
            async for pmsg in client.iter_messages("agecomputer", filter=InputMessagesFilterPinned(), limit=10):
                if _is_age_excel(pmsg) and int(pmsg.id) not in seen_cids:
                    seen_cids.add(int(pmsg.id))
                    candidates.append(pmsg)
        except Exception:
            try:
                pinned = await client.get_messages("agecomputer", ids=InputMessagePinned())
                if _is_age_excel(pinned) and int(pinned.id) not in seen_cids:
                    seen_cids.add(int(pinned.id))
                    candidates.append(pinned)
            except Exception:
                pass

        # 2) ALWAYS scan latest 120 messages too (newer unpinned Excel beats stale pinned Excel!)
        try:
            async for msg in client.iter_messages("agecomputer", limit=120):
                if _is_age_excel(msg) and int(msg.id) not in seen_cids:
                    seen_cids.add(int(msg.id))
                    candidates.append(msg)
        except Exception as exc:
            logger.debug("Age recent message scan warning: %s", exc)

        # Pick the newest candidate by (edit_date or post_date, msg_id)
        candidate = None
        if candidates:
            def _msg_sort_key(m: Any) -> tuple:
                dt_eff = getattr(m, "edit_date", None) or getattr(m, "date", None)
                ts = dt_eff.timestamp() if dt_eff else 0.0
                is_xlsx = 1 if str(getattr(m.file, "name", "") or "").lower().endswith(".xlsx") else 0
                return (is_xlsx, ts, int(getattr(m, "id", 0) or 0))

            candidates.sort(key=_msg_sort_key, reverse=True)
            candidate = candidates[0]

        if candidate is not None:
            prev_state = store.cache_store.get_sync_state("age_xlsx")
            prev_meta = _load_age_meta()
            eff_dt_obj = getattr(candidate, "edit_date", None) or getattr(candidate, "date", None)
            msg_dt = ""
            if eff_dt_obj:
                try:
                    cdate = eff_dt_obj
                    if cdate.tzinfo is None:
                        cdate = cdate.replace(tzinfo=timezone.utc)
                    msg_dt = cdate.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
                except Exception:
                    msg_dt = eff_dt_obj.strftime("%Y-%m-%d")
            fname = str(candidate.file.name or "age_latest.xlsx") if candidate.file else "age_latest.xlsx"
            fname_dt = extract_iso_date(fname)
            candidate_dt = fname_dt or msg_dt
            doc_id = int(getattr(candidate.document, "id", 0) or 0)
            edit_ts = int(getattr(candidate, "edit_date", None).timestamp()) if getattr(candidate, "edit_date", None) else 0
            doc_sig = f"{int(candidate.id)}:{doc_id}:{edit_ts}"

            same_doc = (
                not force
                and prev_meta.get("doc_sig") == doc_sig
                and int(prev_state.get("last_post_id") or 0) == int(candidate.id)
                and bool(store.by_source.get("age_xlsx"))
            )
            if same_doc:
                if candidate_dt:
                    _backfill_age_xlsx_date(
                        candidate_dt,
                        filename=fname,
                        file_hash=str(prev_state.get("file_hash") or ""),
                        msg_id=int(candidate.id),
                        doc_sig=doc_sig,
                    )
                logger.info(
                    "Age Excel msg_id=%s unchanged (doc_sig=%s, date=%s, checked %d candidates), skipping download",
                    candidate.id,
                    doc_sig,
                    candidate_dt or "cached",
                    len(candidates),
                )
                store.last_sync["age_xlsx"] = utc_now_str()
                return len(store.by_source["age_xlsx"])

            logger.info(
                "Downloading newest Age Excel from @agecomputer: %s (msg_id=%s, date=%s, candidates=%d)",
                fname,
                candidate.id,
                candidate_dt,
                len(candidates),
            )
            raw_bytes = await candidate.download_media(bytes)
            if raw_bytes:
                fhash = sha256_bytes(raw_bytes)
                resolved_dt = candidate_dt or extract_xlsx_date(raw_bytes) or datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")
                if not force and prev_state.get("file_hash") == fhash and store.by_source.get("age_xlsx"):
                    _backfill_age_xlsx_date(
                        resolved_dt,
                        filename=fname,
                        file_hash=fhash,
                        msg_id=int(candidate.id),
                        doc_sig=doc_sig,
                    )
                    logger.info("Age Excel SHA-256 unchanged (%s, date=%s), skipping re-parse", fhash[:10], resolved_dt)
                    store.cache_store.save_sync_state("age_xlsx", last_post_id=int(candidate.id))
                    store.last_sync["age_xlsx"] = utc_now_str()
                    return len(store.by_source["age_xlsx"])

                os.makedirs(DATA_DIR, exist_ok=True)
                with open(os.path.join(DATA_DIR, "age_latest.xlsx"), "wb") as f:
                    f.write(raw_bytes)
                items = parse_age_xlsx(raw_bytes, file_date=resolved_dt)
                if items:
                    delta = store.set_source_products(
                        "age_xlsx", items, utc_now_str(), file_hash=fhash, last_post_id=int(candidate.id)
                    )
                    _save_age_meta(
                        resolved_dt,
                        filename=fname,
                        file_hash=fhash,
                        msg_id=int(candidate.id),
                        doc_sig=doc_sig,
                    )
                    logger.info("Synced %d Age Computers products (%s, delta=%s)", len(items), resolved_dt, delta)
                    return len(items)
    except Exception as exc:
        logger.error("Failed downloading latest Excel from @agecomputer: %s", exc)

    if not store.by_source.get("age_xlsx"):
        return load_age_fallback_from_disk()
    return len(store.by_source.get("age_xlsx", []))


async def sync_r23_remote() -> int:
    """Optionally download latest R23 .xls if R23_XLS_URL is configured; always reload disk R23."""
    if R23_XLS_URL:
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.get(R23_XLS_URL, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                    if resp.status == 200:
                        raw = await resp.read()
                        if raw:
                            fn = os.path.basename(R23_XLS_URL.split("?")[0]) or "r23_remote.xls"
                            res = ingest_r23_bytes(raw, filename=fn, persist=True)
                            if res.get("ok"):
                                return int(res.get("r23_count", 0))
        except Exception as exc:
            logger.warning("Failed remote R23 sync from R23_XLS_URL: %s", exc)
    return load_r23_from_disk()


async def sync_all(client: TelegramClient) -> Dict[str, int]:
    async with _catalog_sync_lock:
        return await _sync_catalog(client)


async def _sync_catalog(client: TelegramClient) -> Dict[str, int]:
    load_unidis()
    load_darian(store, utc_now_str())
    load_fortpro_from_disk()
    if not store.by_source.get("delcom"):
        load_delcom_json_from_disk()
    await sync_r23_remote()
    await sync_telegram_channel_posts(client, "delcomuz", "Delcom", "delcom", limit=250)
    await sync_age_pinned_excel(client)
    await sync_telegram_channel_posts(client, "agecomputer", "Age Computers", "age_tg", limit=150)
    if R23_TG_CHANNEL:
        await sync_telegram_channel_posts(client, R23_TG_CHANNEL, "R23", "r23", limit=150)
    await index_telegram_photos_via_telethon(client, cards_db, "delcomuz", limit=300)
    await index_telegram_photos_via_telethon(client, cards_db, "agecomputer", limit=500)
    # Each DB worker opens its own connections. Keep notifications and
    # zero-search invalidation on the Telegram event loop.
    cards = await asyncio.to_thread(cards_db.sync_from_catalog, store)
    sync_cards_incremental(cards)
    await warm_catalog()
    try:
        v6_res = await asyncio.to_thread(v6_engine.on_catalog_synced)
        restocks = v6_res.get("restock_matches") or []
        if restocks and client is not None and client.is_connected():
            lines = ["🔔 SMART DEMAND — KUTILAYOTGAN MAHSULOTLAR BAZADA PAYDO BO'LDI:"]
            for rm in restocks[:10]:
                lines.append(
                    f"• {rm['requested_query']} ({rm['request_count']}× so'ralgan) → {rm['matched_product']} — {rm['price_formatted']}"
                )
                for cust in rm.get("consenting_customers") or []:
                    try:
                        cid = int(cust["telegram_id"])
                        await client.send_message(
                            cid,
                            f"Assalomu alaykum! Siz avval so'ragan mahsulot sotuvga keldi:\n\n"
                            f"• {rm['matched_product']}\n"
                            f"💰 Narxi: {rm['price_formatted']}\n\n"
                            f"Buyurtma berish uchun yozishingiz mumkin.",
                        )
                    except Exception:
                        pass
                v6_engine.demand.mark_notified(rm["demand_id"])
            try:
                restock_msg = "\n".join(lines)
                _remember_saved_bot_text(restock_msg)
                sent_rm = await client.send_message("me", restock_msg)
                _remember_saved_bot_msg(sent_rm)
            except Exception:
                pass
    except Exception as exc:
        logger.warning("V6 post-sync hook error: %s", exc)
    c = store.counts()
    logger.info("Full incremental sync complete: %s", c)
    if failover_watchdog.enabled and failover_watchdog.can_act():
        try:
            await failover_sync.push_all(force=False)
        except Exception as exc:
            logger.debug("Post-sync failover push skipped: %s", exc)
    return c


async def warm_catalog():
    if hasattr(zero_search, "warm_index"):
        count, ms = await asyncio.to_thread(zero_search.warm_index)
        start = time.perf_counter()
        await asyncio.to_thread(zero_search.search_candidates, "G102 Logitech")
        logger.info("Product index ready rows=%d warm_ms=%.1f sample_ms=%.1f", count, ms,
                    (time.perf_counter()-start)*1000)


async def initial_sync(client: TelegramClient) -> None:
    # The persisted catalog is already loaded. A slow supplier or restock
    # scan must not hold up registration of the Telegram listeners.
    try:
        await sync_all(client)
        await asyncio.to_thread(v6_engine.healing.create_backup, note="startup_v7")
    except Exception as exc:
        logger.warning("Startup catalog refresh or backup failed: %s", type(exc).__name__)


async def periodic_sync_loop(client: TelegramClient) -> None:
    cycles = 0
    while True:
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
        cycles += 1
        try:
            await sync_all(client)
            v6_engine.voice.maybe_unload_idle()
            v6_engine.crm.purge_expired_customers()
            # Automatic rotating backup every 6 sync cycles (~6 hours)
            if cycles % 6 == 0:
                v6_engine.healing.create_backup(note="scheduled_auto")
        except Exception as exc:
            logger.error("Periodic sync error: %s", exc)
            await v6_engine.healing.notify_admin_error("periodic_sync", str(exc))


async def daily_delcom_1900_loop() -> None:
    """Every day at 19:00 Asia/Tashkent (UTC+5), incrementally sync new/edited @delcomuz posts & Excel/JSON."""
    while True:
        wait_sec = seconds_until_next_1900_tashkent()
        logger.info("Daily 19:00 Tashkent Delcom sync scheduled in %.0f seconds", wait_sec)
        await asyncio.sleep(wait_sec)
        try:
            await asyncio.to_thread(
                run_incremental_delcom_sync,
                data_dir=DATA_DIR,
                excel_out_dir=DATA_DIR,
                store=store,
                regenerate_excels=True,
            )
            sync_cards_incremental(await asyncio.to_thread(cards_db.sync_from_catalog, store))
            await warm_catalog()
            if active_miniapp_ctx is not None:
                active_miniapp_ctx.bump_version()
        except Exception as exc:
            logger.error("Daily 19:00 Delcom sync error: %s", exc)


_CACHED_SESSION_OBJECTS: Dict[str, Any] = BoundedLRUDict(maxsize=200)


def _sync_v6_after_query(
    text: str,
    res: Dict[str, Any],
    *,
    sid: str = "",
    record_demand: bool = True,
) -> None:
    """Persist Smart Memory sessions, record Zero-Token telemetry, and log missing products to Smart Demand (0 AI tokens)."""
    try:
        is_not_found = bool(res.get("not_found")) or res.get("reason") == "no_match"
        if record_demand and is_not_found and len(text.strip()) >= 4 and not text.strip().startswith("."):
            v6_engine.demand.record_missing_product(query=text.strip(), telegram_id=sid)
        if res.get("should_reply"):
            if sid:
                live_sess = store.chat_sessions.get(sid)
                if isinstance(live_sess, PCBuildResult):
                    v6_engine.memory.save_session(sid, serialize_build(live_sess), "pc_build", live_sess, 1)
                elif isinstance(live_sess, list) and live_sess:
                    v6_engine.memory.save_session(sid, serialize_custom_list(live_sess), "custom_config")
            qtype = (
                "not_found_fallback"
                if res.get("not_found")
                else (
                    "budget_build"
                    if res.get("is_budget_build")
                    else ("config" if res.get("is_config") else ("discount_negotiation" if res.get("is_discount") else "search"))
                )
            )
            used_ai = int(res.get("router_level", 0) or 0) > 0
            v6_engine.zero_token.log_query(
                query_type=qtype,
                used_ai=used_ai,
                provider=str(res.get("router_provider") or "zero_token"),
                input_tokens=int(res.get("input_tokens", 0) or 0),
                output_tokens=int(res.get("output_tokens", 0) or 0),
                cost_usd=float(res.get("cost_usd", 0.0) or 0.0),
                latency_ms=float(res.get("latency_ms", 0.0) or 0.0),
                cache_hit=bool(res.get("cache_hit", False)),
                session_id=sid,
            )
        elif record_demand and is_not_found and len(text.strip()) >= 4 and not text.strip().startswith("."):
            v6_engine.zero_token.log_query(
                query_type="unfound_demand",
                used_ai=False,
                provider="zero_token_demand",
                latency_ms=float(res.get("latency_ms", 0.0) or 0.0),
                session_id=sid,
            )
    except Exception as exc:
        logger.debug("V6 post-query sync skip: %s", exc)


async def process_smart_query(
    text: str,
    *,
    session_id: Optional[str] = None,
    user_id: str = "",
    include_admin: bool = False,
    record_profit: bool = False,
    reply_on_no_match: bool = False,
    target_store: Optional[CatalogStore] = None,
    target_router: Optional[SmartModelRouter] = None,
    target_guard: Optional[APIGuard] = None,
    target_agent: Optional[AntigravityPriceAgent] = None,
) -> Dict[str, Any]:
    """
    Unified AIDelcom V6 Hybrid Query Pipeline (100% V5 compatible):
      1. Per-user rate limit check (APIGuard)
      2. V6 Zero-Token Smart Profit discount floor & Smart Memory targeted follow-ups (when session exists)
      3. Request coalescing (merges duplicate concurrent identical queries)
      4. Smart Query Cache + Level 0 local NLU / RapidFuzz / Rules (0 tokens!)
      5. Escalate to Level 1/2 or Antigravity SDK AI-Agent ONLY on complex/unresolved queries
      6. Guaranteed UZS-only polite reply on hardware not-found when reply_on_no_match=True
      7. Persist V6 Smart Memory sessions, Zero-Token telemetry, and Smart Demand.
    """
    st = target_store or store
    rt = target_router or ai_router
    gd = target_guard or api_guard
    ag = target_agent or antigravity_agent
    uid = str(user_id or session_id or "anon")
    use_v6_hooks = target_store is None

    ok_rate, rate_reason = gd.check_user_rate_limit(uid)
    if not ok_rate:
        return {
            "should_reply": True,
            "reason": rate_reason,
            "matches_count": 0,
            "router_level": 0,
            "router_provider": "api_guard",
            "reply": "⏳ Juda ko'p so'rov yuborildi. Iltimos, 1 daqiqadan so'ng qayta urinib ko'ring.",
        }

    sid = str(session_id or "")

    # V6 Zero-Token stateful handlers (Smart Profit discount floor & Smart Memory targeted edits)
    if use_v6_hooks and sid:
        try:
            t_v6 = time.perf_counter()
            if DISCOUNT_ASK_RE.search(text):
                cust_obj = v6_engine.crm.get_customer(sid) or {}
                d_res = v6_engine._handle_discount_request(text, sid, cust_obj.get("category", "yangi"))
                if d_res and d_res.get("should_reply"):
                    d_res["router_level"] = 0
                    d_res["input_tokens"] = 0
                    d_res["output_tokens"] = 0
                    d_res["latency_ms"] = round((time.perf_counter() - t_v6) * 1000.0, 2)
                    _sync_v6_after_query(text, d_res, sid=sid, record_demand=False)
                    return d_res
            m_res = v6_engine.memory.handle_advanced_followup(st, sid, text)
            if m_res and m_res.get("should_reply"):
                m_res["router_level"] = 0
                m_res["input_tokens"] = 0
                m_res["output_tokens"] = 0
                m_res["latency_ms"] = round((time.perf_counter() - t_v6) * 1000.0, 2)
                _sync_v6_after_query(text, m_res, sid=sid, record_demand=False)
                return m_res
        except Exception as exc:
            logger.debug("V6 stateful pre-check skip: %s", exc)

    has_sess = st.has_session(sid) or (use_v6_hooks and bool(sid and v6_engine.memory.get_session(sid)))
    coalesce_key = f"{uid if has_sess else 'pub'}|{int(include_admin)}|{int(reply_on_no_match)}|{st.currency_display}|{text.strip().lower()}"
    cache_ckey = ""
    if st.cache_store is not None:
        scope = "admin" if include_admin else "customer"
        cache_ckey = st.cache_store.make_query_key(text, scope=scope, currency=st.currency_display)

    async def _execute() -> Dict[str, Any]:
        # Step 0: Check Smart Query Cache BEFORE any AI escalation (never call AI twice for same query!)
        if not has_sess and not record_profit and st.cache_store is not None and cache_ckey:
            cached = st.cache_store.get_query_cache(cache_ckey)
            if cached is not None:
                t_c = time.perf_counter()
                out_c = dict(cached)
                out_c["router_level"] = 0
                out_c["router_provider"] = "smart_cache"
                out_c["router_model"] = "local_cache"
                out_c["cache_hit"] = True
                out_c["input_tokens"] = 0
                out_c["output_tokens"] = 0
                out_c["cost_usd"] = 0.0
                out_c["latency_ms"] = round((time.perf_counter() - t_c) * 1000.0, 2)
                if sid and cache_ckey in _CACHED_SESSION_OBJECTS:
                    st.chat_sessions[sid] = _CACHED_SESSION_OBJECTS[cache_ckey]
                st.cache_store.record_telemetry(
                    user_id=uid,
                    query_type=str(out_c.get("query_type") or "price_search"),
                    level=0,
                    provider="smart_cache",
                    model="local_cache",
                    cache_hit=True,
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=0.0,
                    latency_ms=out_c["latency_ms"],
                )
                return out_c

        # Step 1: Try Level 0 local routing first (<1ms, 0 tokens)
        local_routed = rt.route_local(text, st.usd_rate, has_session=has_sess)

        # Step 2: Technical analog special flow (rule-based + cache first; Level 2 ONLY if low confidence!)
        if local_routed.intent == "analog":
            analog_info = st.find_technical_analogs(local_routed.analog_target or text, limit=5)
            if analog_info.get("needs_ai") and rt.has_ai_provider() and analog_info.get("candidates"):
                ai_sel = await rt.select_analog_with_level2(
                    local_routed.analog_target or text,
                    analog_info["candidates"][:10],
                    user_id=uid,
                )
                if ai_sel is not None:
                    ai_sel.analog_target = local_routed.analog_target or text
                    return st.handle_query(
                        text,
                        include_admin=include_admin,
                        routed_intent=ai_sel,
                        session_id=sid or None,
                        record_profit=record_profit,
                        user_id=uid,
                        reply_on_no_match=reply_on_no_match,
                    )
            return st.handle_query(
                text,
                include_admin=include_admin,
                routed_intent=local_routed,
                session_id=sid or None,
                record_profit=record_profit,
                user_id=uid,
                reply_on_no_match=reply_on_no_match,
            )

        # Step 3: Tender / non-standard complex config -> Level 2 with top 5-10 pre-filtered candidates
        if local_routed.intent == "tender" and rt.has_ai_provider():
            cands = [{k: v for k, v in c.items() if k != "_product"} for c in st.prefilter_candidates(text, limit=8)]
            routed_l2 = await rt.route_async(
                text, st.usd_rate, has_session=has_sess, user_id=uid, candidates=cands, force_ai_level=2
            )
            return st.handle_query(
                text,
                include_admin=include_admin,
                routed_intent=routed_l2,
                session_id=sid or None,
                record_profit=record_profit,
                user_id=uid,
                reply_on_no_match=reply_on_no_match,
            )

        # Step 4: Execute Level 0 directly (covers 90%+ of all queries with 0 tokens!)
        res = ai_router.ai_switch.run_local(
            "catalog", st.handle_query, text,
            include_admin=include_admin,
            routed_intent=local_routed,
            session_id=sid or None,
            record_profit=record_profit,
            user_id=uid,
            reply_on_no_match=reply_on_no_match,
        )

        # Step 5: Escalate to Level 1 ONLY if Level 0 could not match and query looks like complex typo/mixed prose
        if (
            not res.get("should_reply")
            and res.get("reason") in ("no_match", "not_hardware_query")
            and rt.has_ai_provider()
            and rt.classify_complexity(text, local_routed, local_matched=False) >= 1
        ):
            cands = [{k: v for k, v in c.items() if k != "_product"} for c in st.prefilter_candidates(text, limit=8)]
            routed_l1 = await rt.route_async(
                text, st.usd_rate, has_session=has_sess, user_id=uid, candidates=cands, force_ai_level=1
            )
            if routed_l1.level > 0 and (routed_l1.intent != "other" or routed_l1.extracted_items):
                return st.handle_query(
                    text,
                    include_admin=include_admin,
                    routed_intent=routed_l1,
                    session_id=sid or None,
                    record_profit=record_profit,
                    use_cache=False,
                    user_id=uid,
                    reply_on_no_match=reply_on_no_match,
                )

        # Step 5b: Escalate unresolved or ambiguous hardware questions to Antigravity SDK AI-Agent (opt-in)
        if (
            (not res.get("should_reply") or res.get("not_found"))
            and res.get("reason") not in ("chitchat", "auto_reply_disabled")
            and ag.is_available()
        ):
            agent_res = await ag.answer_query(text, session_id=sid or None, store=st)
            if agent_res.get("should_reply") and agent_res.get("reply"):
                return agent_res

        return res

    result, was_coalesced = await gd.coalesce(coalesce_key, _execute)
    if was_coalesced and isinstance(result, dict):
        result = dict(result)
        result["coalesced"] = True
    if cache_ckey and sid and sid in st.chat_sessions:
        _CACHED_SESSION_OBJECTS[cache_ckey] = st.chat_sessions[sid]
    if use_v6_hooks and isinstance(result, dict):
        _sync_v6_after_query(text, result, sid=sid, record_demand=True)
    return result


TPLINK_840_EQUIV_QUERIES = [
    "840 tplink",
    "Router tplink 840",
    "TP-Link TL-WR840N",
    "tplink840",
    "роутер 840",
    "wifi router 840",
]


def _shared_switch() -> bool:
    return (store.local_router is ai_router and zero_search._router is ai_router
            and ai_router.ai_switch is v6_engine.ai_switch is v6_engine.voice.ai_switch)


def _switch_usage():
    return ai_router.ai_switch.usage(v6_engine.db, BOOT_TIME_UTC)


def run_search_health_probe() -> Dict[str, Any]:
    """
    Fast (<15ms, 0 AI tokens, zero DB mutation) product search health check:
      1. Verifies live catalog search returns in-stock UZS results at 0 AI tokens.
      2. Verifies all 6 TP-Link 840 query phrasings resolve to the EXACT SAME canonical product/target,
         never return wrong-category items (like HP EliteOne 840 or MSI B840M),
         always produce a non-empty UZS-only reply (even if OOS), and use 0 AI tokens.
    """
    t0 = time.perf_counter()
    counts = store.counts()
    fresh_items = store.fresh_products()
    if not fresh_items:
        return {
            "ok": False,
            "reason": "empty_catalog",
            "total_products": counts.get("total", 0),
            "fresh_products": 0,
            "tokens_used": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # Background health work must not touch active Telegram sessions or
    # mutate the search index while a customer query reads it.
    search_probe = ZeroTokenSearchEngine(store, cards_db, zero_search.public_base_url)
    # 1. Live in-stock search probe (pick known item or first fresh item)
    probe_q = "TP-Link TL-WR841N" if any("wr841" in p.search_text for p in fresh_items) else (
        "RTX 5060" if any("5060" in p.search_text for p in fresh_items) else fresh_items[0].name[:40]
    )
    live_res = store.handle_query(
        probe_q,
        include_admin=False,
        record_profit=False,
        use_cache=False,
        record_telemetry=False,
        reply_on_no_match=True,
    )
    live_reply = str(live_res.get("reply") or "")
    live_ok = (
        bool(live_res.get("should_reply"))
        and int(live_res.get("matches_count", 0) or 0) >= 1
        and ("so'm" in live_reply)
        and ("$" not in live_reply)
        and int(live_res.get("input_tokens", 0) or 0) == 0
    )

    # 2. All 6 TP-Link 840 queries equivalence + UZS-only + never-silent + 0-token probe
    targets = set()
    all_replied = True
    all_uzs_only = True
    no_false_positive = True
    zero_tokens = True
    per_query: Dict[str, str] = {}

    has_router_price = any(
        re.search(r"\b(?:tl[- ]?)?wr84[01]n\b", p.name + " " + p.model, re.I)
        for p in fresh_items
    )
    for q in TPLINK_840_EQUIV_QUERIES:
        no_price_expected = False
        zt = search_probe.process_message(q, session_id="", include_admin=False, is_bot_api=True)
        if zt.mode in ("single_card", "priced_card") and zt.product:
            target_id = str(zt.product.get("canonical_key") or zt.product.get("display_name") or "")
            rep_txt = zt.caption
            toks = int(zt.tokens_used or 0)
            per_query[q] = f"card:{zt.product.get('display_name')}"
        else:
            q_res = store.handle_query(
                q,
                include_admin=False,
                record_profit=False,
                use_cache=False,
                record_telemetry=False,
                reply_on_no_match=True,
            )
            rep_txt = str(q_res.get("reply") or "")
            target_id = str(q_res.get("canonical_target") or (q_res.get("reply") or "")[:60])
            toks = int(q_res.get("input_tokens", 0) or 0) + int(q_res.get("output_tokens", 0) or 0)
            if not q_res.get("should_reply"):
                all_replied = False
            no_price_expected = (
                not has_router_price
                and bool(q_res.get("not_found"))
                and not q_res.get("alternatives_count")
                and "katalogda topilmadi" in rep_txt
            )
            per_query[q] = f"legacy:{q_res.get('reason') or 'matched'}:{target_id}"
        targets.add(target_id)
        if not rep_txt.strip():
            all_replied = False
        if "$" in rep_txt or ("so'm" not in rep_txt and not no_price_expected):
            all_uzs_only = False
        if any(bad in rep_txt.lower() for bad in ("eliteone", "b840m", "hdwt840", "keystone")):
            no_false_positive = False
        if toks != 0:
            zero_tokens = False

    equiv_ok = len(targets) == 1 and all_replied and all_uzs_only and no_false_positive and zero_tokens
    return {
        "ok": live_ok and equiv_ok,
        "live_query": probe_q,
        "live_search_ok": live_ok,
        "tplink_840_equivalence_ok": equiv_ok,
        "tplink_840_unique_targets": len(targets),
        "all_replied": all_replied,
        "uzs_only": all_uzs_only,
        "no_false_positive": no_false_positive,
        "tokens_used": 0,
        "sample_results": per_query,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


async def run_v6_live_selftest(
    client: Optional[TelegramClient] = None,
    send_telegram: bool = False,
    test_card_query: str = "",
) -> Dict[str, Any]:
    """
    Execute real end-to-end V6 verification against the live catalog (0 AI tokens, zero DB pollution)
    including all 6 TP-Link 840 equivalence checks, not-found fallback, and live Telegram delivery.
    """
    binfo = get_build_info()
    counts = store.counts()
    freshness = store.freshness_report()
    age_date = str(freshness.get("age_xlsx", {}).get("latest_date") or "nomaʼlum")
    checks: Dict[str, Any] = {}
    test_sid = "__v6_live_selftest__"

    try:
        # 1. Database & Age Excel date check
        checks["catalog_db"] = {
            "ok": counts.get("total", 0) >= 4000,
            "total": counts.get("total", 0),
            "counts": counts,
        }
        checks["age_excel_date"] = {
            "ok": bool(extract_iso_date(age_date)),
            "latest_date": age_date,
            "age_days": freshness.get("age_xlsx", {}).get("age_days"),
        }

        # 2. V6 Zero-Token RapidFuzz Search (0 tokens)
        zt_hits = v6_engine.zero_token.fuzzy_search("rtx 5060", limit=3)
        checks["v6_zero_token_search"] = {
            "ok": len(zt_hits) > 0,
            "matches": len(zt_hits),
            "top_match": zt_hits[0].name[:60] if zt_hits else "",
            "tokens_used": 0,
        }

        # 2b. TP-Link 840 6-query equivalence + UZS-only + never-silent check (0 tokens)
        search_probe = await asyncio.to_thread(run_search_health_probe)
        checks["tplink_840_equivalence"] = {
            "ok": bool(search_probe.get("tplink_840_equivalence_ok")),
            "unique_targets": search_probe.get("tplink_840_unique_targets"),
            "uzs_only": search_probe.get("uzs_only"),
            "all_replied": search_probe.get("all_replied"),
            "no_false_positive": search_probe.get("no_false_positive"),
            "tokens_used": 0,
        }

        # 3. V6 Smart Memory (PC build -> SQLite persist -> targeted qty edit, 0 tokens)
        b_res = await process_smart_query(
            "800$ ga gaming kompyuter yig'ib ber",
            session_id=test_sid,
            user_id=test_sid,
            include_admin=False,
            record_profit=False,
        )
        saved_sess = v6_engine.memory.get_session(test_sid)
        m_res = await process_smart_query(
            "Yana 2 dona qo'sh",
            session_id=test_sid,
            user_id=test_sid,
            include_admin=False,
            record_profit=False,
        )
        checks["v6_smart_memory"] = {
            "ok": bool(b_res.get("should_reply") and saved_sess and m_res.get("should_reply")),
            "session_persisted": bool(saved_sess),
            "followup_replied": bool(m_res.get("should_reply")),
            "tokens_used": int(b_res.get("input_tokens", 0) or 0) + int(m_res.get("input_tokens", 0) or 0),
        }

        # 4. V6 Smart Profit Discount Floor (0 tokens)
        d_res = await process_smart_query(
            "3% chegirma qilib bering",
            session_id=test_sid,
            user_id=test_sid,
            include_admin=False,
            record_profit=False,
        )
        checks["v6_smart_profit_discount"] = {
            "ok": bool(d_res.get("should_reply") and d_res.get("is_discount")),
            "final_uzs": d_res.get("final_uzs", 0),
            "discount_uzs": d_res.get("discount_uzs", 0),
            "tokens_used": 0,
        }

        # 5. V6 Smart Stock check (0 tokens)
        if zt_hits:
            stk = v6_engine.stock.check_stock(zt_hits[0], requested_qty=5)
            checks["v6_smart_stock"] = {
                "ok": bool(stk.customer_status_uz),
                "status": stk.customer_status_uz,
            }
        else:
            checks["v6_smart_stock"] = {"ok": False, "status": "no_product"}

        # 6. V6 Smart Tender / Document analyzer (non-persisting dry check, 0 tokens)
        t_res = v6_engine.tender.analyze_spec("i5 12400f\nRTX 4060\n16GB DDR4", title="selftest", save=False)
        checks["v6_smart_tender_doc"] = {
            "ok": int(t_res.get("items_count", 0)) >= 2 and int(t_res.get("total_uzs", 0)) > 0,
            "items_count": int(t_res.get("items_count", 0)),
            "total_uzs": int(t_res.get("total_uzs", 0)),
            "tokens_used": 0,
        }

        # 7. V6 Self-Healing health check
        v6_h = v6_engine.healing.health_report(tg_connected=tg_connected, catalog_counts=counts)
        checks["v6_self_healing"] = {
            "ok": v6_h.get("status") == "healthy" and bool(v6_h.get("database_ok")),
            "status": v6_h.get("status"),
            "memory_rss_mb": v6_h.get("memory_rss_mb"),
            "backups_count": v6_h.get("backups_count"),
        }
    finally:
        store.chat_sessions.pop(test_sid, None)
        v6_engine.memory.clear_session(test_sid)

    all_ok = all(bool(v.get("ok")) for v in checks.values())
    status_text = format_bot_status_text()
    passed_cnt = sum(1 for v in checks.values() if v.get("ok"))
    summary_lines = [
        f"🧪 AIDelcom V{__version__.split('.')[0]} Jonli Sinov ({passed_cnt}/{len(checks)} {'✅ O‘TDI' if all_ok else '⚠️ TEKSHIRING'}):",
        f"• Versiya: v{binfo['version']} | Commit: {binfo['commit_short']} | Deploy: {binfo['deployed_at_uzt']}",
        f"• Baza: {counts.get('total', 0)} ta | Age Excel sana: {age_date}",
        f"• Zero-Token qidiruv: {'✅' if checks['v6_zero_token_search']['ok'] else '❌'} (0 token)",
        f"• TP-Link 840 6× ekvivalent + UZS-only: {'✅' if checks['tplink_840_equivalence']['ok'] else '❌'} (0 token)",
        f"• Smart Memory (build + edit): {'✅' if checks['v6_smart_memory']['ok'] else '❌'} (0 token)",
        f"• Smart Profit (chegirma himoyasi): {'✅' if checks['v6_smart_profit_discount']['ok'] else '❌'} (0 token)",
        f"• Smart Stock: {'✅' if checks['v6_smart_stock']['ok'] else '❌'}",
        f"• Smart Tender/Doc: {'✅' if checks['v6_smart_tender_doc']['ok'] else '❌'} (0 token)",
        f"• Self-Healing: {'✅' if checks['v6_self_healing']['ok'] else '❌'} ({checks['v6_self_healing'].get('memory_rss_mb')} MB)",
    ]
    report_text = "\n".join(summary_lines)

    tg_delivery: Dict[str, Any] = {"sent": False, "status_msg_id": None, "report_msg_id": None}
    card_probe: Optional[Dict[str, Any]] = None
    if send_telegram and client is not None and client.is_connected():
        try:
            _remember_saved_bot_text(status_text)
            m1 = await client.send_message("me", status_text)
            _remember_saved_bot_msg(m1)
            _remember_saved_bot_text(report_text)
            m2 = await client.send_message("me", report_text)
            _remember_saved_bot_msg(m2)
            tg_delivery = {
                "sent": True,
                "status_msg_id": getattr(m1, "id", None),
                "report_msg_id": getattr(m2, "id", None),
            }
            if test_card_query:
                zt_card = zero_search.process_message(test_card_query, session_id="", include_admin=False, is_bot_api=False)
                if zt_card.product:
                    sent_photo = await send_telethon_product_card(
                        client,
                        "me",
                        zt_card.product,
                        zt_card.caption,
                        remember_saved=True,
                    )
                    card_probe = {
                        "query": test_card_query,
                        "mode": zt_card.mode,
                        "tokens_used": zt_card.tokens_used,
                        "product_id": zt_card.product.get("product_id"),
                        "category": zt_card.product.get("category"),
                        "category_label": zt_card.product.get("category_label"),
                        "specs": zt_card.product.get("specs"),
                        "sent_photo": sent_photo,
                        "caption": zt_card.caption,
                    }
                    tg_delivery["card_probe"] = card_probe
            telegram_reply_stats["last_probe_ok"] = True
            telegram_reply_stats["last_probe_at"] = utc_now_str()
            telegram_reply_stats["last_probe_msg_id"] = getattr(m2, "id", None)
        except Exception as exc:
            tg_delivery = {"sent": False, "error": str(exc)}
            telegram_reply_stats["last_probe_ok"] = False
            telegram_reply_stats["last_probe_at"] = utc_now_str()
            telegram_reply_stats["last_reply_error"] = str(exc)[:240]

    return {
        "ok": all_ok,
        "build_info": binfo,
        "passed": passed_cnt,
        "total_checks": len(checks),
        "checks": checks,
        "status_text": status_text,
        "report_text": report_text,
        "telegram_delivery": tg_delivery,
    }


def format_v5_stats_report() -> str:
    """Format compact Telegram admin report for .stats / .tokens command."""
    binfo = get_build_info()
    rep = store.cache_store.get_monitoring_report(
        daily_cost_limit_usd=api_guard.daily_cost_limit_usd,
        monthly_cost_limit_usd=api_guard.monthly_cost_limit_usd,
    )
    lines = [
        f"📊 AIDELCOM {binfo['major']} (v{binfo['version']} · {binfo['commit_short']}) — TOKEN & ROUTER MONITORING ({rep['date']})\n",
        f"📨 Kunlik so'rovlar: {rep['daily_requests']} ta",
        f"⚡ AI'siz bajarilgan (Level 0 + Cache): {rep['non_ai_requests']} ta ({rep['non_ai_pct']}%)",
        f"🧠 AI chaqiruvlar: {rep['ai_calls']} ta (L1: {rep['level1_calls']} | L2: {rep['level2_calls']})",
        f"🔤 Token sarfi: {format_int(rep['input_tokens'])} in / {format_int(rep['output_tokens'])} out (jami: {format_int(rep['total_tokens'])})",
        f"♻️ Tejalgan tokenlar: {format_int(rep['saved_tokens'])} ({rep['token_savings_pct']}% tejash)",
        f"💵 Kunlik xarajat: ${rep['daily_cost_usd']:.4f} / ${rep['daily_cost_limit_usd']:.2f}",
        f"📆 Oylik xarajat: ${rep['monthly_cost_usd']:.4f} / ${rep['monthly_cost_limit_usd']:.2f}",
        f"💾 Cache samaradorligi: {rep['cache_hit_rate_pct']}% ({rep['cache_hits']} hit / {rep['cache_misses']} miss)",
        f"⏱ O'rtacha javob tezligi: {rep['avg_latency_ms']:.1f} ms (L0: {rep['level0_avg_latency_ms']:.1f} ms)",
    ]
    if rep["cost_by_model"]:
        lines.append("\n🤖 Modellar bo'yicha:")
        for m in rep["cost_by_model"][:6]:
            lines.append(
                f"   • {m['model']} (L{m['level']}): {m['calls']} ta | "
                f"{format_int(m['input_tokens'] + m['output_tokens'])} tok | ${m['cost_usd']:.4f}"
            )
    return "\n".join(lines)


PUBLIC_BASE_URL = (os.environ.get("PUBLIC_BASE_URL") or "https://delcom-ai-agent-production.up.railway.app").rstrip("/")


# ============================================================================
# HTTP HEALTH, UNIFIED PUBLIC API v1 (Website / Telegram / ChatGPT) & SYNC API
# ============================================================================

def check_api_auth(request: web.Request) -> bool:
    import hmac

    if not BOT_API_KEY:
        return False
    auth = request.headers.get("Authorization", "")
    key = request.headers.get("X-API-Key", "")
    return hmac.compare_digest(auth, f"Bearer {BOT_API_KEY}") or hmac.compare_digest(key, BOT_API_KEY)


miniapp_storage = MiniAppStorage(db_path=os.path.join(DATA_DIR, "miniapp.db"))

failover_sync = FailoverStateSynchronizer(
    watchdog=failover_watchdog,
    store=store,
    miniapp_storage=miniapp_storage,
    v6_db=v6_engine.db,
    cards_db=cards_db,
    sync_interval_s=float(os.environ.get("FAILOVER_SYNC_INTERVAL", "60") or "60"),
)


def _schedule_control_state_push() -> None:
    if not failover_watchdog.enabled or not failover_watchdog.can_act():
        return
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(failover_sync.push_control_state())
    except RuntimeError:
        pass


store._on_state_saved = _schedule_control_state_push


_PRIVATE_NO_CORS_PREFIXES = (
    "/api/admin/",
    "/api/v6/admin/",
    "/api/profit",
    "/api/settings",
    "/api/fortpro",
    "/api/r23",
    "/api/compare",
    "/api/sync",
    "/api/sync-delcom",
    "/api/search",
    "/api/v1/monitoring",
)


@web.middleware
async def cors_middleware(request: web.Request, handler) -> web.StreamResponse:
    if request.method == "OPTIONS":
        resp: web.StreamResponse = web.Response(status=204)
    else:
        resp = await handler(request)
    if request.path == "/health" or request.path.startswith(_PRIVATE_NO_CORS_PREFIXES):
        resp.headers["Cache-Control"] = "private, no-store"
        return resp
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-API-Key, X-Telegram-Init-Data"
    return resp


def build_openapi_spec() -> Dict[str, object]:
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "AIDelcom Unified Hardware Pricing & PC Builder API",
            "version": "2.0.0",
            "description": (
                "Yagona mahsulotlar bazasi va avtomatik kompyuter yig'ish algoritmi "
                "(Website, Telegram Bot va ChatGPT Actions uchun mijoz-xavfsiz API)."
            ),
        },
        "servers": [{"url": PUBLIC_BASE_URL}],
        "paths": {
            "/api/v1/products": {
                "get": {
                    "operationId": "searchProducts",
                    "summary": "Kompyuter qismlari narxini qidirish (mijoz narxi, so'mda)",
                    "parameters": [
                        {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 5}},
                    ],
                    "responses": {"200": {"description": "Mos mahsulotlar ro'yxati (faqat sotuv narxi)"}},
                }
            },
            "/api/v1/quote": {
                "post": {
                    "operationId": "calculateQuote",
                    "summary": "Erkin matn bo'yicha narx hisoblash, budjet sborka, tahrirlash va narxsiz chiqarish",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["text"],
                                    "properties": {
                                        "text": {"type": "string", "description": "Masalan: '800$ ga kompyuter xisoplab ber' yoki '840 tplink'"},
                                        "session_id": {"type": "string", "description": "Oldingi konfiguratsiyani eslab qolish uchun chat/sessiya ID"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "Mijozga tayyor konfiguratsiya yoki narx javobi"}},
                }
            },
            "/api/v1/build": {
                "post": {
                    "operationId": "buildPcForBudget",
                    "summary": "$500-$5000 budjetga 20+ variant ichidan eng unumdor mos PC yig'ish",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["budget_usd"],
                                    "properties": {
                                        "budget_usd": {"type": "number", "minimum": 500, "maximum": 5000},
                                        "role": {"type": "string", "enum": ["gaming", "office", "design", "render", "universal"], "default": "universal"},
                                        "with_monitor": {"type": "boolean", "default": False},
                                        "with_keyboard": {"type": "boolean", "default": False},
                                        "with_mouse": {"type": "boolean", "default": False},
                                        "prefer_platform": {"type": "string", "enum": ["intel", "amd"]},
                                        "session_id": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "Strukturaviy mijoz-xavfsiz PC konfiguratsiyasi"}},
                }
            },
            "/api/v1/agents": {
                "get": {
                    "operationId": "listConnectedAgents",
                    "summary": "AIDelcom'ga ulangan 20 ta ixtisoslashgan AI-agent va GitHub integratsiya nuqtalari ro'yxati",
                    "responses": {"200": {"description": "20 ta ulangan agent ro'yxati va protokol ma'lumotlari"}},
                }
            },
            "/api/v1/agents/dispatch": {
                "post": {
                    "operationId": "dispatchAgentQuery",
                    "summary": "Erkin so'rovni 20 ta ixtisoslashgan agent orasidan eng mosiga avtomatik yo'naltirish",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["text"],
                                    "properties": {
                                        "text": {"type": "string"},
                                        "session_id": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "Tanlangan agentning mijoz-xavfsiz javobi"}},
                }
            },
            "/mcp": {
                "post": {
                    "operationId": "mcpJsonRpc",
                    "summary": "Model Context Protocol (MCP) JSON-RPC 2.0 serveri (20 ta tool — n8n, Dify, Cursor, Claude, Antigravity uchun)",
                    "responses": {"200": {"description": "MCP JSON-RPC 2.0 javobi"}},
                }
            },
        },
    }


def build_web_app(client: Optional[TelegramClient] = None) -> web.Application:
    global active_miniapp_ctx
    app = web.Application(middlewares=[cors_middleware], client_max_size=15 * 1024 * 1024)

    # A full live-catalog diagnostic can take seconds. Coalesce simultaneous
    # requests and keep the Telegram event loop free while the probe runs.
    search_check_task = None
    last_check_key = None
    last_check_started = 0.0

    async def search_check():
        nonlocal search_check_task, last_check_key, last_check_started
        key = tuple(sorted(store.last_sync.items()))
        now = time.monotonic()
        if search_check_task is None or (search_check_task.done() and (
                search_check_task.cancelled() or search_check_task.exception() is not None
                or key != last_check_key or now - last_check_started > 90)):
            last_check_key = key
            last_check_started = now
            search_check_task = asyncio.create_task(asyncio.to_thread(run_search_health_probe))
        return await asyncio.shield(search_check_task)

    async def ready(_request: web.Request) -> web.Response:
        # No catalog scans, customer data, active probes or financial details.
        lease_ok = failover_watchdog.can_act()
        online = bool(lease_ok and tg_connected and client is not None and client.is_connected()
                      and telegram_reply_stats.get("dm_listener_active")
                      and telegram_reply_stats.get("saved_messages_listener_active"))
        products = store.counts().get("total", 0)
        ok = online and products > 0
        return web.json_response({
            "ok": ok, "version": __version__, "commit": get_build_info()["commit_short"],
            "telegram": online, "catalog_loaded": bool(products),
            "failover_enabled": failover_watchdog.enabled,
            "failover_role": failover_watchdog.role,
            "failover_lease": lease_ok,
            "local_only": local_only(), "external_text_routes": len(ai_router._provider_chain(1)),
            "switch_shared": _shared_switch(), "agents_connected": len(agent_hub.agents),
        }, status=200 if ok else 503, headers={"Cache-Control": "no-store"})

    async def health(request: web.Request) -> web.Response:
        global _LAST_HEALTH_TG_PROBE_TS
        # Public monitoring must be cheap, read-only and independent of sales data.
        if not miniapp_ctx.check_admin_auth(request):
            return web.json_response({
                "ok": True, "version": __version__, "commit_id": get_build_info()["commit_short"],
            }, headers={"Cache-Control": "no-store"})
        binfo = get_build_info()
        mon = store.cache_store.get_monitoring_report(
            daily_cost_limit_usd=api_guard.daily_cost_limit_usd,
            monthly_cost_limit_usd=api_guard.monthly_cost_limit_usd,
        )
        ai_stats = v6_engine.zero_token.get_usage_stats()
        search_health = await search_check()

        tg_live_connected = bool(tg_connected and (client is None or client.is_connected()))
        probe_requested = request.query.get("probe_telegram") in ("1", "true", "yes")
        probe_result: Optional[Dict[str, Any]] = None
        if probe_requested and client is not None and client.is_connected():
            now_ts = time.time()
            if (now_ts - _LAST_HEALTH_TG_PROBE_TS) >= 30.0:
                _LAST_HEALTH_TG_PROBE_TS = now_ts
                try:
                    probe_msg = (
                        f"✅ AIDelcom {binfo['major']} Health Check ({binfo['commit_short']}): "
                        f"Server OK | Qidiruv {'OK' if search_health['ok'] else 'WARN'} "
                        f"({search_health['latency_ms']}ms, 0 token) | Telegram javob tizimi faol."
                    )
                    _remember_saved_bot_text(probe_msg)
                    sent_p = await client.send_message("me", probe_msg)
                    _remember_saved_bot_msg(sent_p)
                    telegram_reply_stats["last_probe_ok"] = True
                    telegram_reply_stats["last_probe_at"] = utc_now_str()
                    telegram_reply_stats["last_probe_msg_id"] = getattr(sent_p, "id", None)
                    probe_result = {"sent": True, "msg_id": getattr(sent_p, "id", None)}
                except Exception as exc:
                    telegram_reply_stats["last_probe_ok"] = False
                    telegram_reply_stats["last_probe_at"] = utc_now_str()
                    telegram_reply_stats["last_reply_error"] = str(exc)[:240]
                    probe_result = {"sent": False, "error": str(exc)}
            else:
                probe_result = {"sent": False, "throttled": True}

        tg_reply_health = {
            "ok": bool(
                tg_live_connected
                and telegram_reply_stats.get("dm_listener_active")
                and telegram_reply_stats.get("saved_messages_listener_active")
                and (telegram_reply_stats.get("last_probe_ok") is not False)
            ) if client is not None else True,
            "connected": tg_live_connected,
            **telegram_reply_stats,
        }
        if probe_result is not None:
            tg_reply_health["active_probe"] = probe_result

        v6_h = v6_engine.healing.health_report(
            tg_connected=tg_live_connected,
            catalog_counts=store.counts(),
            ai_status=ai_stats["limits"],
        )
        if not search_health["ok"]:
            v6_h["warnings"].append("Product search health probe failed")
            v6_h["status"] = "degraded"
        if client is not None and not tg_reply_health["ok"]:
            v6_h["warnings"].append("Telegram listener or reply delivery degraded")
            v6_h["status"] = "degraded"

        return web.json_response(
            {
                "ok": bool(search_health["ok"] or store.counts().get("total", 0) == 0),
                "service": "delcom-price-bot",
                "product_name": __product_name__,
                "version": __version__,
                "commit_id": binfo["commit_short"],
                "deployed_at": binfo["deployed_at_uzt"],
                "build_info": binfo,
                "telegram_connected": tg_live_connected,
                "bot_api_active": bool(tg_bot_runner and tg_bot_runner.active),
                "auto_reply_enabled": store.auto_reply_enabled,
                "admin_notify_enabled": store.admin_notify_enabled,
                "disabled_chats_count": len(store.disabled_chats),
                "markup_mode": store.markup_mode,
                "markup_percent": store.markup_percent,
                "markup_fixed_usd": store.markup_fixed_usd,
                "product_margins": store.product_margins,
                "usd_rate": store.usd_rate,
                "currency_display": store.currency_display,
                "ai_router_providers": ai_router.active_providers(),
                "ai_switch": ai_router.switch_status(),
                "antigravity_agent": antigravity_agent.status(),
                "agents_hub": agent_hub.summary(),
                "omnigent": omnigent_harness.status(),
                "ram": get_ram_snapshot(),
                "counts": store.counts(),
                "v5_cards": cards_db.get_stats(),
                "freshness": store.freshness_report(),
                "search_health": search_health,
                "telegram_reply_health": tg_reply_health,
                "r23_report": store.r23_last_report,
                "profit_today": store.get_profit_summary(),
                "zero_token": {
                    "today_requests": ai_stats["today_requests"],
                    "today_zero_token_pct": ai_stats["today_zero_token_pct"],
                    "today_tokens": ai_stats["today_tokens"],
                    "today_cost_usd": ai_stats["today_cost_usd"],
                    "avg_latency_ms": ai_stats["today_avg_latency_ms"],
                    "rapidfuzz_enabled": ai_stats["rapidfuzz_enabled"],
                },
                "v6_health": v6_h,
                "voice_status": v6_engine.voice.status(),
                "last_sync": store.last_sync,
                "v5_monitoring": {
                    "daily_requests": mon["daily_requests"],
                    "non_ai_pct": mon["non_ai_pct"],
                    "ai_calls": mon["ai_calls"],
                    "saved_tokens": mon["saved_tokens"],
                    "token_savings_pct": mon["token_savings_pct"],
                    "cache_hit_rate_pct": mon["cache_hit_rate_pct"],
                    "avg_latency_ms": mon["avg_latency_ms"],
                    "daily_cost_usd": mon["daily_cost_usd"],
                    "monthly_cost_usd": mon["monthly_cost_usd"],
                },
                "api_guard": api_guard.status_summary(),
                "failover": failover_watchdog.status_snapshot(),
                "failover_sync": failover_sync.status(),
                "low_memory_mode": LOW_MEMORY_MODE,
            }
        )

    async def openapi_json(_request: web.Request) -> web.Response:
        return web.json_response(build_openapi_spec())

    async def api_v1_products(request: web.Request) -> web.Response:
        t0 = time.perf_counter()
        q = (request.query.get("q") or "").strip()
        try:
            limit = int(request.query.get("limit") or "5")
        except ValueError:
            limit = 5
        items = store.search_public(q, limit=limit)
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if q:
            store.cache_store.record_telemetry(
                user_id=request.remote or "web",
                query_type="price_search",
                level=0,
                provider="local_nlu",
                model="local_nlu",
                cache_hit=False,
                input_tokens=0,
                output_tokens=0,
                latency_ms=lat_ms,
                status="ok" if items else "no_match",
            )
        return web.json_response(
            {
                "ok": True,
                "query": q,
                "count": len(items),
                "currency": store.currency_display,
                "usd_rate": store.usd_rate,
                "router_level": 0,
                "latency_ms": lat_ms,
                "items": items,
            }
        )

    async def api_v1_quote(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "JSON object expected"}, status=400)
        text = str(body.get("text", "")).strip()[:2000]
        sid = str(body.get("session_id") or "").strip()[:120]
        uid = str(body.get("user_id") or sid or request.remote or "web")[:120]
        record_profit = bool(body.get("record_profit", True))
        reply_on_no_match = bool(body.get("reply_on_no_match", True))

        # Strict customer security: never allow dot-commands on public endpoint
        if text.startswith("."):
            return web.json_response(
                {"ok": True, "should_reply": False, "reason": "admin_command_blocked", "matches_count": 0, "reply": ""}
            )

        res = await process_smart_query(
            text,
            session_id=sid or None,
            user_id=uid,
            include_admin=False,
            record_profit=record_profit,
            reply_on_no_match=reply_on_no_match,
        )
        safe_keys = (
            "should_reply",
            "reason",
            "reply",
            "matches_count",
            "not_found",
            "canonical_target",
            "alternatives_count",
            "alternatives",
            "is_budget_build",
            "is_config",
            "is_no_price",
            "is_compare",
            "is_analog",
            "is_export",
            "export_format",
            "role",
            "budget_usd",
            "total_sell_usd",
            "total_sell_uzs",
            "qty_multiplier",
            "stock_check",
            "compatible",
            "candidates_evaluated",
            "chosen_vendor",
            "router_level",
            "router_provider",
            "router_model",
            "cache_hit",
            "latency_ms",
            "input_tokens",
            "output_tokens",
        )
        safe_payload = {k: res[k] for k in safe_keys if k in res}
        if sid:
            safe_payload["session_id"] = sid
        return web.json_response({"ok": True, **safe_payload})

    async def api_v1_analog(request: web.Request) -> web.Response:
        q = (request.query.get("q") or "").strip()
        if not q or q.startswith("."):
            return web.json_response({"ok": False, "error": "Missing query ?q="}, status=400)
        uid = str(request.remote or "web")
        res = await process_smart_query(f"{q} analog", user_id=uid, include_admin=False, record_profit=False)
        return web.json_response(
            {
                "ok": True,
                "query": q,
                "should_reply": res.get("should_reply", False),
                "analogs": res.get("analogs", []),
                "reply": res.get("reply", ""),
                "router_level": res.get("router_level", 0),
                "router_provider": res.get("router_provider", "local_rules"),
                "cache_hit": res.get("cache_hit", False),
                "latency_ms": res.get("latency_ms", 0.0),
            }
        )

    async def api_v1_export_excel(request: web.Request) -> web.StreamResponse:
        t0 = time.perf_counter()
        body = await request.json()
        sid = str(body.get("session_id") or "").strip()
        title = str(body.get("title") or "AIDelcom — Tijorat taklifi (so'mda)")
        rows = body.get("items") if isinstance(body.get("items"), list) else store.get_session_export_rows(sid)
        if not rows:
            return web.json_response({"ok": False, "error": "Eksport uchun mahsulotlar topilmadi"}, status=400)
        xlsx = generate_excel_bytes(rows, title=title)
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        store.cache_store.record_telemetry(
            user_id=sid or request.remote or "web",
            query_type="table_export",
            level=0,
            provider="local_python",
            model="local_nlu",
            latency_ms=lat_ms,
        )
        return web.Response(
            body=xlsx,
            headers={
                "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "Content-Disposition": 'attachment; filename="aidelcom_taklif.xlsx"',
            },
        )

    async def api_v1_export_pdf(request: web.Request) -> web.StreamResponse:
        t0 = time.perf_counter()
        body = await request.json()
        sid = str(body.get("session_id") or "").strip()
        title = str(body.get("title") or "AIDelcom — Tijorat taklifi (so'mda)")
        rows = body.get("items") if isinstance(body.get("items"), list) else store.get_session_export_rows(sid)
        if not rows:
            return web.json_response({"ok": False, "error": "Eksport uchun mahsulotlar topilmadi"}, status=400)
        pdf = generate_pdf_bytes(rows, title=title)
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        store.cache_store.record_telemetry(
            user_id=sid or request.remote or "web",
            query_type="table_export",
            level=0,
            provider="local_python",
            model="local_nlu",
            latency_ms=lat_ms,
        )
        return web.Response(
            body=pdf,
            headers={
                "Content-Type": "application/pdf",
                "Content-Disposition": 'attachment; filename="aidelcom_taklif.pdf"',
            },
        )

    async def api_v1_build(request: web.Request) -> web.Response:
        t0 = time.perf_counter()
        body = await request.json()
        try:
            budget = float(body.get("budget_usd", 0))
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "error": "Invalid budget_usd"}, status=400)
        if budget < MIN_BUDGET_USD or budget > MAX_BUDGET_USD:
            return web.json_response(
                {"ok": False, "error": f"Budget must be between ${int(MIN_BUDGET_USD)} and ${int(MAX_BUDGET_USD)}"},
                status=400,
            )

        role = str(body.get("role", "universal")).lower()
        if role not in ("gaming", "office", "design", "render", "universal"):
            role = "universal"
        with_monitor = bool(body.get("with_monitor", False))
        with_keyboard = bool(body.get("with_keyboard", False))
        with_mouse = bool(body.get("with_mouse", False))
        want_table = bool(body.get("table", False))
        prefer_platform = body.get("prefer_platform")
        if prefer_platform not in ("intel", "amd"):
            prefer_platform = None
        sid = str(body.get("session_id") or "").strip()
        record_profit = bool(body.get("record_profit", True))

        build = build_pc_for_budget(
            store,
            budget_usd=budget,
            role=role,
            with_monitor=with_monitor,
            with_keyboard=with_keyboard,
            with_mouse=with_mouse,
            prefer_platform=prefer_platform,
            router_provider="api_v1_local",
        )
        if build is None:
            return web.json_response({"ok": False, "error": "No compatible build found in current catalog"}, status=404)

        if sid:
            store.chat_sessions[sid] = build
        if record_profit:
            store.record_quote(
                sid,
                f"API build ${int(budget)} {role}",
                build.total_cost_usd,
                build.total_sell_usd,
                build.total_cost_uzs,
                build.total_sell_uzs,
                kind="api_build",
            )

        lat_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        store.cache_store.record_telemetry(
            user_id=sid or request.remote or "web",
            query_type="budget_build",
            level=0,
            provider="local_nlu",
            model="local_nlu",
            latency_ms=lat_ms,
        )

        public_parts = [
            {
                "slot": slot,
                "name": strip_supplier_artifacts(part.product.name),
                "qty": qty,
                "price_usd": part.sell_usd,
                "price_uzs": part.sell_uzs,
            }
            for slot, part, qty in build.parts
        ]
        return web.json_response(
            {
                "ok": True,
                "budget_usd": build.budget_usd,
                "role": build.role,
                "with_monitor": build.with_monitor,
                "with_keyboard": build.with_keyboard,
                "with_mouse": build.with_mouse,
                "compatible": build.compatible,
                "compatibility_notes": build.compatibility_notes,
                "candidates_evaluated": build.candidates_evaluated,
                "chosen_vendor": build.chosen_vendor,
                "total_sell_usd": build.total_sell_usd,
                "total_sell_uzs": build.total_sell_uzs,
                "router_level": 0,
                "latency_ms": lat_ms,
                "parts": public_parts,
                "reply": format_customer_build(
                    build,
                    currency_display=store.currency_display,
                    usd_rate=store.usd_rate,
                    want_table=want_table,
                ),
                "session_id": sid or None,
            }
        )

    async def api_search(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        text = str(body.get("text", ""))
        include_admin = bool(body.get("admin", False))
        sid = str(body.get("session_id") or "").strip() or None
        record_profit = bool(body.get("record_profit", False))
        res = await process_smart_query(
            text,
            session_id=sid,
            user_id=sid or "admin_api",
            include_admin=include_admin,
            record_profit=record_profit,
        )
        return web.json_response({"ok": True, **res})

    async def api_profit(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        day_str = (request.query.get("date") or "").strip() or None
        return web.json_response({"ok": True, **store.get_profit_summary(day_str=day_str)})

    async def api_monitoring(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        day_str = (request.query.get("date") or "").strip() or None
        mon = store.cache_store.get_monitoring_report(
            day_uz=day_str,
            daily_cost_limit_usd=api_guard.daily_cost_limit_usd,
            monthly_cost_limit_usd=api_guard.monthly_cost_limit_usd,
        )
        return web.json_response({"ok": True, "monitoring": mon, "api_guard": api_guard.status_summary()})

    async def api_settings(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        if "markup_mode" in body and body["markup_mode"] in ("percent", "fixed"):
            store.markup_mode = str(body["markup_mode"])
        if "markup_percent" in body:
            store.markup_percent = float(body["markup_percent"])
        if "markup_fixed_usd" in body:
            store.markup_fixed_usd = float(body["markup_fixed_usd"])
        if "product_margins" in body and isinstance(body["product_margins"], dict):
            store.product_margins = body["product_margins"]
        if "usd_rate" in body:
            store.usd_rate = float(body["usd_rate"])
        if "currency_display" in body:
            store.currency_display = str(body["currency_display"])
        if "auto_reply_enabled" in body:
            store.auto_reply_enabled = bool(body["auto_reply_enabled"])
        if "admin_notify_enabled" in body:
            store.admin_notify_enabled = bool(body["admin_notify_enabled"])
        if "disabled_chats" in body and isinstance(body["disabled_chats"], list):
            store.disabled_chats = {int(cid) for cid in body["disabled_chats"] if str(cid).lstrip("-").isdigit()}
        if "disable_chat_id" in body:
            store.disable_chat(body["disable_chat_id"], persist=False)
        if "enable_chat_id" in body:
            store.enable_chat(body["enable_chat_id"], persist=False)
        store.save_state()
        v6_engine._sync_profit_config_from_store()
        return web.json_response(
            {
                "ok": True,
                "markup_mode": store.markup_mode,
                "markup_percent": store.markup_percent,
                "markup_fixed_usd": store.markup_fixed_usd,
                "product_margins": store.product_margins,
                "usd_rate": store.usd_rate,
                "currency_display": store.currency_display,
                "auto_reply_enabled": store.auto_reply_enabled,
                "admin_notify_enabled": store.admin_notify_enabled,
                "disabled_chats": store.list_disabled_chats(),
            }
        )

    async def api_upload_fortpro(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await request.json()
        files = body.get("files") or []
        if not files:
            return web.json_response({"ok": False, "error": "No files provided"}, status=400)
        os.makedirs(DATA_DIR, exist_ok=True)
        for old in glob.glob(os.path.join(DATA_DIR, "fortpro_*.csv")):
            os.remove(old)
        for idx, item in enumerate(files, 1):
            raw = base64.b64decode(item["content_b64"])
            with open(os.path.join(DATA_DIR, f"fortpro_{idx}.csv"), "wb") as f:
                f.write(raw)
        count = load_fortpro_from_disk()
        sync_cards_incremental(await asyncio.to_thread(cards_db.sync_from_catalog, store))
        if active_miniapp_ctx is not None:
            active_miniapp_ctx.bump_version()
        return web.json_response(
            {"ok": True, "fortpro_count": count, "delta": store.last_sync_delta.get("fortpro"), "counts": store.counts()}
        )

    async def api_upload_r23(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        raw = b""
        filename = "r23_latest.xls"
        ctype = (request.content_type or "").lower()
        if "multipart/" in ctype:
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "file" or part.filename:
                    filename = part.filename or filename
                    raw = await part.read(decode=False)
                    break
        else:
            body = await request.json()
            filename = str(body.get("filename") or filename)
            b64 = str(body.get("content_b64") or "")
            if b64:
                raw = base64.b64decode(b64)
        if not raw:
            return web.json_response({"ok": False, "error": "No R23 file provided"}, status=400)
        res = ingest_r23_bytes(raw, filename=filename, persist=True)
        return web.json_response(res)

    async def api_compare(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        q = (request.query.get("q") or "").strip()
        only_dup = request.query.get("duplicates_only") in ("1", "true", "yes")
        only_in_stock = request.query.get("in_stock", "1") not in ("0", "false", "no")
        try:
            limit = max(1, min(int(request.query.get("limit") or "25"), 100))
        except ValueError:
            limit = 25
        groups = store.compare_suppliers(query=q, only_in_stock=only_in_stock, only_duplicates=only_dup, limit=limit)
        cheapest = store.find_cheapest_available(q) if q else None
        return web.json_response(
            {
                "ok": True,
                "query": q,
                "count": len(groups),
                "cheapest_available": cheapest,
                "comparisons": groups,
            }
        )

    async def api_sync(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if client is None:
            return web.json_response({"ok": False, "error": "Telegram client unavailable"}, status=503)
        counts = await sync_all(client)
        return web.json_response(
            {"ok": True, "counts": counts, "delta": store.last_sync_delta, "freshness": store.freshness_report()}
        )

    async def api_sync_delcom(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        res = await asyncio.to_thread(
            run_incremental_delcom_sync,
            data_dir=DATA_DIR,
            excel_out_dir=DATA_DIR,
            store=store,
            regenerate_excels=True,
        )
        return web.json_response(res)

    async def api_a2a_agent_card(_request: web.Request) -> web.Response:
        return web.json_response(agent_hub.build_a2a_agent_card())

    async def api_v1_agents_list(_request: web.Request) -> web.Response:
        sep = agent_hub.separated_agent_report()
        return web.json_response(
            {
                "ok": True,
                "total_agents": len(agent_hub.agents),
                "internal_agents_count": sep["internal_agents"]["count"],
                "external_agents_registered": sep["external_agents"]["adapters_registered"],
                "external_agents_connected_verified": sep["external_agents"]["connected_verified_count"],
                "agents": agent_hub.list_agents(),
                "mcp_endpoint": f"{PUBLIC_BASE_URL}/mcp",
                "agent_card_endpoint": f"{PUBLIC_BASE_URL}/.well-known/agent.json",
                "external_agents_endpoint": f"{PUBLIC_BASE_URL}/api/v1/agents/external",
                "github_integrations": GITHUB_AGENT_ECOSYSTEM,
            }
        )

    async def api_v1_external_agents(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, **agent_hub.separated_agent_report()})

    async def api_v1_external_agents_probe(request: web.Request) -> web.Response:
        if not check_api_auth(request):
            return web.json_response({"ok": False, "error": "Admin authorization required"}, status=401)
        try:
            body = await request.json() if request.can_read_body else {}
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        allow_http = bool(body.get("allow_external_http", False))
        max_retries = max(0, min(int(body.get("max_retries", 2)), 2))
        report = await agent_hub.probe_external_agents(
            allow_external_http=allow_http,
            max_retries=max_retries,
        )
        return web.json_response({"ok": True, **report})

    async def api_v1_agents_dispatch(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        text = str((body or {}).get("text") or (body or {}).get("query") or "").strip()
        if not text:
            return web.json_response({"ok": False, "error": "Missing 'text' field"}, status=400)
        if text.startswith("."):
            return web.json_response({"ok": False, "error": "Admin dot-commands are blocked on public API"}, status=400)
        sid = str((body or {}).get("session_id") or "").strip()
        res = await agent_hub.dispatch(text, session_id=sid, include_admin=check_api_auth(request))
        return web.json_response(res)

    async def api_v1_agent_run(request: web.Request) -> web.Response:
        agent_id = request.match_info.get("agent_id", "").strip()
        try:
            body = await request.json() if request.can_read_body else {}
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "JSON object expected"}, status=400)
        sid = str(body.get("session_id") or "").strip()
        res = await agent_hub.run_agent(agent_id, body, session_id=sid, include_admin=check_api_auth(request))
        status = 200 if res.get("ok") else (404 if "Unknown agent_id" in str(res.get("error", "")) else 400)
        return web.json_response(res, status=status)

    async def api_mcp_endpoint(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )
        if not isinstance(payload, dict):
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
                status=400,
            )
        res = await agent_hub.handle_mcp_jsonrpc(payload, include_admin=check_api_auth(request))
        return web.json_response(res)

    async def api_v1_orchestrate_status(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, **omnigent_harness.status()})

    async def api_v1_orchestrate(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "JSON object expected"}, status=400)
        text = str(body.get("text") or body.get("query") or "").strip()[:1500]
        if not text:
            return web.json_response({"ok": False, "error": "Missing 'text' field"}, status=400)
        mode = str(body.get("mode") or "auto").strip()
        crew_id = str(body.get("crew_id") or "").strip() or None
        ext_id = str(body.get("external_agent_id") or "").strip() or None
        sid = str(body.get("session_id") or "").strip()[:120]
        res = await omnigent_harness.orchestrate(
            text,
            mode=mode,
            crew_id=crew_id,
            external_agent_id=ext_id,
            session_id=sid,
            include_admin=check_api_auth(request),
        )
        return web.json_response(res, status=200 if res.get("ok") else 400)

    app.router.add_get("/readyz", ready)
    app.router.add_get("/health", health)
    app.router.add_get("/openapi.json", openapi_json)
    app.router.add_get("/.well-known/agent.json", api_a2a_agent_card)
    app.router.add_get("/api/v1/agents", api_v1_agents_list)
    app.router.add_get("/api/v1/agents/external", api_v1_external_agents)
    app.router.add_post("/api/v1/agents/external/probe", api_v1_external_agents_probe)
    app.router.add_post("/api/v1/agents/dispatch", api_v1_agents_dispatch)
    app.router.add_post("/api/v1/agents/{agent_id}/run", api_v1_agent_run)
    app.router.add_get("/api/v1/orchestrate/status", api_v1_orchestrate_status)
    app.router.add_post("/api/v1/orchestrate", api_v1_orchestrate)
    app.router.add_post("/mcp", api_mcp_endpoint)
    app.router.add_get("/api/v1/products", api_v1_products)
    app.router.add_post("/api/v1/quote", api_v1_quote)
    app.router.add_get("/api/v1/analog", api_v1_analog)
    app.router.add_post("/api/v1/export/excel", api_v1_export_excel)
    app.router.add_post("/api/v1/export/pdf", api_v1_export_pdf)
    app.router.add_post("/api/v1/build", api_v1_build)
    app.router.add_get("/api/v1/monitoring", api_monitoring)
    app.router.add_post("/api/search", api_search)
    app.router.add_get("/api/profit", api_profit)
    app.router.add_post("/api/settings", api_settings)
    app.router.add_post("/api/fortpro", api_upload_fortpro)
    app.router.add_post("/api/r23", api_upload_r23)
    app.router.add_get("/api/compare", api_compare)
    app.router.add_post("/api/sync", api_sync)
    app.router.add_post("/api/sync-delcom", api_sync_delcom)

    miniapp_ctx = MiniAppContext(
        store=store,
        storage=miniapp_storage,
        tg_client=client,
        sync_callback=(lambda: sync_all(client)) if client is not None else None,
        bot_api_key=BOT_API_KEY,
        cards_db=cards_db,
        card_worker=card_worker,
        zero_search=zero_search,
        api_guard=api_guard,
        r23_upload_callback=ingest_r23_bytes,
    )
    active_miniapp_ctx = miniapp_ctx
    register_miniapp_routes(app, miniapp_ctx)

    async def _publish_channel(content: str, media_path: str = "") -> bool:
        if client is None or not client.is_connected():
            return False
        target_ch = (os.environ.get("MARKETING_CHANNEL") or "me").strip()
        try:
            if target_ch == "me":
                _remember_saved_bot_text(content)
            if media_path and os.path.exists(media_path):
                sent_pub = await client.send_file(target_ch, media_path, caption=content[:1024])
            else:
                sent_pub = await client.send_message(target_ch, content)
            if target_ch == "me":
                _remember_saved_bot_msg(sent_pub)
            return True
        except Exception as exc:
            logger.error("Marketing publish error: %s", exc)
            return False

    async def _telegram_selftest(send_telegram: bool = True, test_card_query: str = "") -> Dict[str, Any]:
        return await run_v6_live_selftest(
            client=client,
            send_telegram=send_telegram,
            test_card_query=test_card_query,
        )

    def _health_extra() -> Dict[str, Any]:
        tg_live = bool(tg_connected and (client is None or client.is_connected()))
        return {
            "search_health": run_search_health_probe(),
            "telegram_reply_health": {
                "ok": bool(
                    tg_live
                    and telegram_reply_stats.get("dm_listener_active")
                    and telegram_reply_stats.get("saved_messages_listener_active")
                    and (telegram_reply_stats.get("last_probe_ok") is not False)
                ) if client is not None else True,
                "connected": tg_live,
                **telegram_reply_stats,
            },
        }

    register_v6_routes(
        app,
        v6=v6_engine,
        miniapp_ctx=miniapp_ctx,
        is_tg_connected=lambda: tg_connected,
        publish_channel_cb=_publish_channel if client is not None else None,
        build_info_cb=get_build_info,
        telegram_selftest_cb=_telegram_selftest,
        health_extra_cb=_health_extra,
    )
    return app


# ============================================================================
# MAIN TELETHON USERBOT RUNTIME
# ============================================================================

async def main() -> None:
    global tg_connected, tg_user_name, card_worker, tg_bot_runner

    if not TG_API_ID or not TG_API_HASH or not TG_SESSION:
        raise SystemExit("ERROR: TG_API_ID, TG_API_HASH, and TG_SESSION must be set.")

    # Pre-load local baseline data immediately (with SHA-256 deduplication)
    load_delcom_json_from_disk()
    load_unidis()
    load_darian(store, utc_now_str())
    load_fortpro_from_disk()
    load_age_fallback_from_disk()
    load_r23_from_disk()
    sync_cards_incremental()

    await warm_catalog()
    if LOW_MEMORY_MODE:
        optimize_runtime_memory(cooldown_map=last_owner_reply, ttl_maps=(last_bot_reply,))

    client = TelegramClient(StringSession(TG_SESSION), TG_API_ID, TG_API_HASH)
    stop_event = asyncio.Event()

    # Start HTTP server FIRST so /health and /readyz stay responsive during lease handshake/quarantine.
    web_app = build_web_app(client)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    binfo = get_build_info()
    logger.info(
        "HTTP server listening on port %d (%s v%s | commit=%s | deploy=%s | failover=%s role=%s low_mem=%s)",
        PORT,
        binfo["product_name"],
        binfo["version"],
        binfo["commit_short"],
        binfo["deployed_at_uzt"],
        failover_watchdog.enabled,
        failover_watchdog.role,
        LOW_MEMORY_MODE,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    # Fail-closed lease gate BEFORE connecting to Telegram!
    if failover_watchdog.enabled:
        logger.info(
            "Failover enabled (node=%s, role=%s): pulling latest synced state and acquiring exclusive lease...",
            failover_watchdog.node_id,
            failover_watchdog.role,
        )
        await failover_sync.pull_all(force=True)
        while not stop_event.is_set():
            if failover_watchdog.role == "primary":
                await failover_watchdog.signal_primary_ready(True)
            acquired, acq_res = await failover_watchdog.try_acquire()
            if acquired:
                logger.info(
                    "Exclusive failover lease granted (node=%s role=%s epoch=%s)",
                    failover_watchdog.node_id,
                    failover_watchdog.role,
                    acq_res.get("lease_epoch"),
                )
                # Pull once more right after lease acquisition to capture any final handover flush.
                await failover_sync.pull_all(force=True)
                break
            reason = str(acq_res.get("reason") or "lease_busy")
            if reason == "duplicate_telethon_session":
                logger.critical(
                    "BLOCKED: Standby Telethon session matches primary session fingerprint! "
                    "Configure a distinct TG_SESSION_BACKUP to prevent AuthKeyDuplicatedError."
                )
                await runner.cleanup()
                raise SystemExit("ERROR: duplicate_telethon_session")
            logger.info("Waiting for failover lease (%s); retrying in 3s...", reason)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                pass
        if stop_event.is_set():
            await runner.cleanup()
            return

    logger.info("Connecting to Telegram via StringSession...")
    try:
        await client.connect()
        if not await client.is_user_authorized():
            if failover_watchdog.enabled:
                await failover_watchdog.release()
            await runner.cleanup()
            raise SystemExit("ERROR: TG_SESSION is not authorized. Please regenerate StringSession.")
        me = await client.get_me()
    except AuthKeyDuplicatedError:
        logger.critical("AuthKeyDuplicatedError detected! Locking Telegram fail-closed and releasing lease.")
        failover_watchdog.mark_auth_key_duplicated()
        try:
            await client.disconnect()
        except Exception:
            pass
        await runner.cleanup()
        raise SystemExit("ERROR: AuthKeyDuplicatedError — generate a dedicated Telethon StringSession.")

    tg_connected = True
    tg_user_name = f"{me.first_name or ''} {me.last_name or ''}".strip()
    logger.info("Telegram authorized successfully! User ID=%s", me.id)

    # Initialize V5 Smart Cards background worker (skipped in 256MB LOW_MEMORY_MODE; synced cards remain active)
    if not LOW_MEMORY_MODE:
        card_worker = CardQueueWorker(
            cards_db=cards_db,
            tg_client=client,
            seed_manifest_path=SEED_MANIFEST_PATH,
            batch_size=20,
            per_item_delay=0.6,
        )
    else:
        card_worker = None

    async def _safe_send_saved(text_msg: str) -> Any:
        if not failover_watchdog.can_act():
            logger.warning("Blocked _safe_send_saved (fail-closed lease inactive)")
            return None
        _remember_saved_bot_text(text_msg)
        sent = await client.send_message(me.id, text_msg)
        _remember_saved_bot_msg(sent)
        return sent

    async def _safe_reply(event: events.NewMessage.Event, text_msg: str, is_saved: bool = False) -> Any:
        if not failover_watchdog.can_act():
            logger.warning("Blocked _safe_reply (fail-closed lease inactive)")
            return None
        if is_saved or event.chat_id == me.id:
            _remember_saved_bot_text(text_msg)
        sent = await event.reply(text_msg)
        if is_saved or event.chat_id == me.id:
            _remember_saved_bot_msg(sent)
        return sent

    async def _safe_send_saved_photo(raw_bytes: bytes, filename: str, caption: str) -> Any:
        if not failover_watchdog.can_act():
            logger.warning("Blocked _safe_send_saved_photo (fail-closed lease inactive)")
            return None
        _remember_saved_bot_text(caption)
        try:
            bio = io.BytesIO(raw_bytes)
            bio.name = filename or "photo.jpg"
            sent = await client.send_file(me.id, bio, caption=caption[:1000])
            _remember_saved_bot_msg(sent)
            return sent
        except Exception:
            return await _safe_send_saved(caption)

    async def _notify_admin_saved(text_msg: str) -> None:
        try:
            await _safe_send_saved(text_msg)
        except Exception as exc:
            logger.debug("Admin notify error: %s", exc)

    def _resume_chat(chat_id: int) -> None:
        last_owner_reply.pop(chat_id, None)
        last_bot_reply.pop(chat_id, None)

    chat_controls = PersonalChatControls(store, me.id, _safe_send_saved, _resume_chat)
    tg_bot_runner = TelegramBotAPIRunner(
        chat_controls=chat_controls,
        store=store,
        storage=miniapp_storage,
        cards_db=cards_db,
        search_engine=zero_search,
        notify_admin_cb=_notify_admin_saved,
        public_base_url=PUBLIC_BASE_URL,
        voice_engine=v6_engine.voice,
        smart_query_cb=process_smart_query,
        failover_watchdog=failover_watchdog,
    )

    async def _notify_owner_unrecognized_photo(
        *,
        chat_id: int,
        cust_name: str,
        cust_username: str,
        caption: str = "",
        reason: str = "",
        raw_bytes: Optional[bytes] = None,
        filename: str = "photo.jpg",
        replied_customer: bool = False,
    ) -> None:
        if not failover_watchdog.can_act():
            return
        user_handle = f" (@{cust_username})" if cust_username else ""
        header = (
            "🔔 Rasmda aniq model tasdiqlanmadi"
            if replied_customer
            else "🔔 Tushunarsiz rasm keldi (mijozga javob berilmadi)"
        )
        lines = [
            header,
            f"👤 Mijoz: {cust_name or 'Telegram Mijoz'}{user_handle}",
            f"🆔 Chat ID: {chat_id}",
        ]
        if caption:
            lines.append(f"📝 Izoh: {caption[:250]}")
        if reason:
            lines.append(f"ℹ️ Sabab: {reason}")
        lines.append("👉 O‘zingiz ko‘rib javob berishingiz mumkin.")
        alert_text = "\n".join(lines)
        try:
            if raw_bytes:
                await _safe_send_saved_photo(raw_bytes, filename or "photo.jpg", alert_text)
            else:
                await _safe_send_saved(alert_text)
        except Exception as exc:
            logger.debug("Owner Saved Messages photo notify error: %s", exc)
        try:
            await tg_bot_runner.send_owner_alert(
                me.id,
                alert_text,
                photo_bytes=raw_bytes,
                filename=filename or "photo.jpg",
            )
        except Exception as exc:
            logger.debug("Owner Bot API photo notify skipped: %s", exc)

    # Launch once the event loop regains control, after registering handlers.
    initial_task = asyncio.create_task(initial_sync(client))

    # Start background hourly incremental sync, daily 19:00 Tashkent Delcom sync, V5 card worker, and Bot API runner
    sync_task = asyncio.create_task(periodic_sync_loop(client))
    daily_1900_task = asyncio.create_task(daily_delcom_1900_loop())
    report_task = asyncio.create_task(daily_sales.owner_loop(v6_engine.db, _safe_send_saved))
    if card_worker is not None:
        card_worker.start()
    tg_bot_runner.start()

    async def _on_lease_lost(reason: str) -> None:
        global tg_connected
        logger.warning("FAIL-CLOSED: lease lost (%s) — pausing Telegram replies & Bot API!", reason)
        tg_connected = False
        telegram_reply_stats["dm_listener_active"] = False
        telegram_reply_stats["saved_messages_listener_active"] = False
        if tg_bot_runner is not None:
            tg_bot_runner.stop()
        if failover_watchdog.role == "standby":
            stop_event.set()
            try:
                await client.disconnect()
            except Exception:
                pass

    async def _on_lease_acquired() -> None:
        global tg_connected
        await failover_sync.pull_all(force=True)
        if not client.is_connected() and not failover_watchdog.status_snapshot().get("auth_key_duplicated"):
            try:
                await client.connect()
            except AuthKeyDuplicatedError:
                failover_watchdog.mark_auth_key_duplicated()
                stop_event.set()
                return
            except Exception as exc:
                logger.warning("Telethon reconnect after lease acquisition failed: %s", exc)
                return
        tg_connected = bool(client.is_connected())
        telegram_reply_stats["dm_listener_active"] = tg_connected
        telegram_reply_stats["saved_messages_listener_active"] = tg_connected
        if tg_bot_runner is not None and tg_connected:
            tg_bot_runner.start()

    async def _on_handover_requested() -> None:
        logger.info("Standby handover requested by recovered primary — flushing state & releasing lease...")
        stop_event.set()
        try:
            await failover_sync.push_all(force=True)
        except Exception:
            pass
        if tg_bot_runner is not None:
            tg_bot_runner.stop()
        try:
            await client.disconnect()
        except Exception:
            pass
        await failover_watchdog.release()

    async def _low_mem_gc_loop() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=300.0)
                break
            except asyncio.TimeoutError:
                optimize_runtime_memory(cooldown_map=last_owner_reply, ttl_maps=(last_bot_reply,))

    watchdog_task = asyncio.create_task(
        failover_watchdog.run_loop(
            on_acquired=_on_lease_acquired,
            on_lost=_on_lease_lost,
            on_handover_requested=_on_handover_requested,
            stop_event=stop_event,
        )
    )
    state_sync_task = asyncio.create_task(failover_sync.run_loop(stop_event=stop_event))
    gc_task = asyncio.create_task(_low_mem_gc_loop()) if LOW_MEMORY_MODE else None

    if failover_watchdog.enabled:
        asyncio.create_task(failover_sync.push_all(force=False))

    async def _send_export_if_requested(chat_target: Any, res: Dict[str, Any]) -> bool:
        if not failover_watchdog.can_act():
            return False
        if not res.get("is_export") or not res.get("export_rows"):
            return False
        fmt = str(res.get("export_format") or "excel")
        rows = list(res["export_rows"])
        if fmt == "pdf":
            raw_doc = generate_pdf_bytes(rows, title="AIDelcom — Tijorat taklifi (so'mda)")
            fname = "aidelcom_taklif.pdf"
        else:
            raw_doc = generate_excel_bytes(rows, title="AIDelcom — Tijorat taklifi (so'mda)")
            fname = "aidelcom_taklif.xlsx"
        bio = io.BytesIO(raw_doc)
        bio.name = fname
        cap = str(res.get("reply") or "📄 Tayyor fayl")
        if chat_target == me.id or chat_target == "me":
            _remember_saved_bot_text(cap)
        sent = await client.send_file(chat_target, bio, caption=cap)
        if chat_target == me.id or chat_target == "me":
            _remember_saved_bot_msg(sent)
        return True

    async def _handle_telegram_product_query(
        event: events.NewMessage.Event,
        text: str,
        *,
        chat_id: int,
        cust_name: str,
        cust_username: str,
        is_saved_messages: bool = False,
    ) -> None:
        """
        Unified Zero-Token-First product query handler shared by BOTH:
          - Customer personal chats (DM)
          - Owner Saved Messages (plain product queries without dot-commands)
        Guarantees:
          - 0 AI tokens for all product lookups & fallbacks
          - Cheapest in-stock supplier across Delcom / Age / FortPro / R23
          - Strictly UZS (so'm) prices in customer-facing replies
          - Never leaves genuine product queries unanswered (polite not-found + closest alternatives)
          - Updates live telegram_reply_stats for /health monitoring.
        """
        chat_type = "saved_messages" if is_saved_messages else "dm"
        sid = str(chat_id)

        # Touch Mini CRM profile for customer DMs (saves phone only if provided by customer)
        if not is_saved_messages:
            try:
                from v6.crm import extract_phone_if_provided
                v6_engine.crm.touch_customer(
                    sid, name=cust_name, username=cust_username, phone=extract_phone_if_provided(text), requested_product=text[:120]
                )
            except Exception:
                pass

        # === AIDelcom V6: Smart Profit Discount Floor & Smart Memory Targeted Edits (0 tokens) ===
        try:
            t_pre = time.perf_counter()
            if DISCOUNT_ASK_RE.search(text):
                cust_obj = v6_engine.crm.get_customer(sid) or {}
                d_res = v6_engine._handle_discount_request(text, sid, cust_obj.get("category", "yangi"))
                if d_res and d_res.get("should_reply"):
                    last_bot_reply[chat_id] = time.time()
                    await _safe_reply(event, str(d_res["reply"])[:4096], is_saved=is_saved_messages)
                    _record_tg_reply(chat_type, True)
                    v6_engine.zero_token.log_query(
                        "discount_negotiation",
                        used_ai=False,
                        provider="zero_token_profit",
                        latency_ms=(time.perf_counter() - t_pre) * 1000.0,
                        session_id=sid,
                    )
                    return
            m_res = v6_engine.memory.handle_advanced_followup(store, sid, text)
            if m_res and m_res.get("should_reply"):
                last_bot_reply[chat_id] = time.time()
                await _safe_reply(event, str(m_res["reply"])[:4096], is_saved=is_saved_messages)
                _record_tg_reply(chat_type, True)
                v6_engine.zero_token.log_query(
                    "smart_memory",
                    used_ai=False,
                    provider="zero_token_memory",
                    latency_ms=(time.perf_counter() - t_pre) * 1000.0,
                    session_id=sid,
                )
                return
        except Exception as exc:
            logger.debug("V6 pre-router skip: %s", exc)

        # === AIDelcom V5/V6: ZERO TOKEN SMART PRODUCT CARDS FIRST (0 AI TOKENS!) ===
        zt = await asyncio.to_thread(
            ai_router.ai_switch.run_local, "product_cards", zero_search.process_message, text,
            session_id=sid,
            include_admin=store.admin_notify_enabled,
            is_bot_api=False,
        )

        if zt.mode == "ignore":
            logger.info("Telegram %s chat=%s ignored (chitchat/empty): %s", chat_type, chat_id, text[:60])
            return

        if zt.mode in ("single_card", "priced_card") and zt.product:
            last_bot_reply[chat_id] = time.time()
            try:
                sent_photo = await send_telethon_product_card(
                    client,
                    chat_id,
                    zt.product,
                    zt.caption,
                    reply_to=event.id,
                    include_price_in_image=zt.include_price_in_image,
                    remember_saved=is_saved_messages,
                )
                _record_tg_reply(chat_type, True)
            except Exception as exc:
                _record_tg_reply(chat_type, False, str(exc))
                logger.error("Failed sending Zero-Token card chat=%s: %s", chat_id, exc)
                return
            try:
                v6_engine.zero_token.log_query(
                    "zero_token_card",
                    used_ai=False,
                    provider="zero_token_cards",
                    latency_ms=float(zt.latency_ms or 0.0),
                    session_id=sid,
                )
            except Exception:
                pass
            logger.info(
                "V6 Zero-Token card reply (%s) chat=%s product=%s verified_img=%s latency=%.1fms tokens=0",
                chat_type,
                chat_id,
                zt.product["product_id"],
                sent_photo,
                zt.latency_ms,
            )
            if not is_saved_messages and store.admin_notify_enabled and zt.admin_reply:
                try:
                    header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                    await _safe_send_saved(header + zt.admin_reply)
                except Exception as exc:
                    logger.warning("Failed sending admin summary: %s", exc)
            return

        if zt.mode == "disambiguate" and zt.text_reply:
            last_bot_reply[chat_id] = time.time()
            try:
                await _safe_reply(event, zt.text_reply, is_saved=is_saved_messages)
                _record_tg_reply(chat_type, True)
            except Exception as exc:
                _record_tg_reply(chat_type, False, str(exc))
                logger.error("Failed sending disambiguation chat=%s: %s", chat_id, exc)
                return
            try:
                v6_engine.zero_token.log_query(
                    "zero_token_disambiguate",
                    used_ai=False,
                    provider="zero_token_cards",
                    latency_ms=float(zt.latency_ms or 0.0),
                    session_id=sid,
                )
            except Exception:
                pass
            logger.info("V6 Disambiguation sent (%s) chat=%s (%d options, tokens=0)", chat_type, chat_id, len(zt.candidates))
            return

        if zt.mode == "kit_album" and zt.album_products:
            last_bot_reply[chat_id] = time.time()
            files_to_send = []
            for p in zt.album_products[:10]:
                fresh = cards_db.get_by_id(p["product_id"])
                if not fresh or not fresh.get("is_ready_verified"):
                    continue
                try:
                    data = await asyncio.to_thread(render_live_product_card, fresh, int(fresh.get("price_uzs") or 0))
                    stream = io.BytesIO(data)
                    stream.name = f"{p['product_id']}_live.jpg"
                    files_to_send.append(stream)
                except Exception as exc:
                    logger.warning("Album card unavailable: %s", exc)
            if files_to_send:
                try:
                    if is_saved_messages:
                        _remember_saved_bot_text(zt.caption)
                    sent_album = await client.send_file(chat_id, files_to_send, caption=zt.caption, reply_to=event.id)
                    if is_saved_messages:
                        if isinstance(sent_album, list):
                            for sm in sent_album:
                                _remember_saved_bot_msg(sm)
                        else:
                            _remember_saved_bot_msg(sent_album)
                    _record_tg_reply(chat_type, True)
                except Exception as exc:
                    _record_tg_reply(chat_type, False, str(exc))
                    logger.error("Failed sending kit album chat=%s: %s", chat_id, exc)
                    return
                try:
                    v6_engine.zero_token.log_query(
                        "zero_token_kit",
                        used_ai=False,
                        provider="zero_token_cards",
                        latency_ms=float(zt.latency_ms or 0.0),
                        session_id=sid,
                    )
                except Exception:
                    pass
                logger.info("V6 Kit album sent (%s) chat=%s (%d cards, tokens=0)", chat_type, chat_id, len(files_to_send))
                return

        if zt.mode == "action_reply" and zt.text_reply:
            last_bot_reply[chat_id] = time.time()
            try:
                await _safe_reply(event, zt.text_reply, is_saved=is_saved_messages)
                _record_tg_reply(chat_type, True)
            except Exception as exc:
                _record_tg_reply(chat_type, False, str(exc))
                logger.error("Failed sending action reply chat=%s: %s", chat_id, exc)
                return
            try:
                v6_engine.zero_token.log_query(
                    "zero_token_action",
                    used_ai=False,
                    provider="zero_token_cards",
                    latency_ms=float(zt.latency_ms or 0.0),
                    session_id=sid,
                )
            except Exception:
                pass
            if not is_saved_messages and zt.action_type == "order" and zt.product:
                try:
                    live_uzs = zero_search.get_live_price_uzs(zt.product)
                    miniapp_storage.create_order(
                        {
                            "customer_name": cust_name,
                            "tg_user_id": str(chat_id),
                            "tg_username": cust_username,
                            "phone": "Telegram DM",
                            "items": [
                                {
                                    "id": zt.product["product_id"],
                                    "name": zt.product["display_name"],
                                    "category": zt.product["category"],
                                    "qty": 1,
                                    "price_uzs": live_uzs,
                                    "price_usd": float(zt.product.get("price_usd") or 0),
                                }
                            ],
                            "total_uzs": live_uzs,
                            "total_usd": float(zt.product.get("price_usd") or 0),
                            "usd_rate": store.usd_rate,
                            "markup_percent": store.markup_percent,
                            "include_assembly": False,
                        }
                    )
                except Exception as exc:
                    logger.warning("Order save error: %s", exc)
            if not is_saved_messages and store.admin_notify_enabled and zt.admin_reply:
                try:
                    header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                    await _safe_send_saved(header + zt.admin_reply)
                except Exception:
                    pass
            return

        # === Multi-Item Price Table, Autonomous PC Builder, Smart Fallback (Never Silent!) & Exports ===
        if len(text) < 2:
            return
        res = await process_smart_query(
            text,
            session_id=sid,
            user_id=sid,
            include_admin=store.admin_notify_enabled,
            record_profit=(not is_saved_messages),
            reply_on_no_match=True,
        )
        logger.info(
            "Telegram %s chat=%s len=%d -> should_reply=%s reason=%s matches=%s L%s provider=%s cache=%s %.1fms",
            chat_type,
            chat_id,
            len(text),
            res["should_reply"],
            res.get("reason", "matched"),
            res["matches_count"],
            res.get("router_level", 0),
            res.get("router_provider", "local_nlu"),
            res.get("cache_hit", False),
            float(res.get("latency_ms", 0.0) or 0.0),
        )
        if not res["should_reply"] or not res["reply"]:
            return

        # Register alternative product IDs in zero_search.pending_choices so replying "1" opens that product card!
        if res.get("not_found") and res.get("alternatives"):
            try:
                alt_pids: List[str] = []
                for alt_item in res["alternatives"][:4]:
                    alt_hits = zero_search.search_candidates(str(alt_item.get("name") or ""), limit=1)
                    if alt_hits:
                        alt_pids.append(str(alt_hits[0][1]["product_id"]))
                if alt_pids:
                    zero_search.pending_choices[sid] = alt_pids
            except Exception:
                pass

        if not is_saved_messages:
            async with client.action(chat_id, "typing"):
                await asyncio.sleep(random.uniform(MIN_TYPING_DELAY, MAX_TYPING_DELAY))

        last_bot_reply[chat_id] = time.time()
        try:
            # Zero-AI Excel/PDF document delivery if customer asked for excel/pdf
            if res.get("is_export") and res.get("export_rows"):
                await _send_export_if_requested(chat_id, res)
            else:
                reply = str(res["reply"])[:4096]
                sent_card = False
                if not res.get("not_found"):
                    zero_search.pending_choices.pop(sid, None)
                    try:
                        cards = await asyncio.to_thread(
                            _catalog_reply_cards, reply, int(res["matches_count"])
                        )
                        if len(cards) == 1 and len(reply.encode("utf-16-le")) <= 2048:
                            card = cards[0]
                            await send_telethon_product_card(
                                client, chat_id, card, reply, reply_to=event.id,
                                remember_saved=is_saved_messages,
                            )
                            # The sender delivers the caption itself for missing images.
                            sent_card = True
                            zero_search.last_product[sid] = card["product_id"]
                        elif len(cards) > 1:
                            zero_search.pending_choices[sid] = [c["product_id"] for c in cards]
                            reply += "\n\nMahsulotni tanlash uchun raqamini yuboring."
                    except Exception as exc:
                        logger.warning("Catalog card unavailable: %s", exc)
                if not sent_card:
                    await _safe_reply(event, reply[:4096], is_saved=is_saved_messages)
            _record_tg_reply(chat_type, True)
            logger.info("Auto-replied (%s) to chat %s (matches=%d, not_found=%s)", chat_type, chat_id, res["matches_count"], bool(res.get("not_found")))
        except Exception as exc:
            _record_tg_reply(chat_type, False, str(exc))
            logger.error("Failed sending reply (%s) chat=%s: %s", chat_type, chat_id, exc)
            return

        # Admin silently receives Cost / Sell / Profit / Supplier / Stock report in Saved Messages (for customer DMs)
        if not is_saved_messages and store.admin_notify_enabled and res.get("admin_reply"):
            try:
                header = f"👤 Mijoz: {cust_name} (ID: {chat_id})\n💬 So'rov: {text[:160]}\n\n"
                await _safe_send_saved((header + str(res["admin_reply"]))[:4096])
            except Exception as exc:
                logger.warning("Failed sending admin P&L summary to Saved Messages: %s", exc)

    # --- Saved Messages Admin Commands, Plain Product Queries & Manual Takeover Tracker ---
    @client.on(events.NewMessage(outgoing=True))
    async def on_outgoing(event: events.NewMessage.Event) -> None:
        if not event.is_private:
            return
        if not failover_watchdog.can_act():
            return
        if event.chat_id == me.id and getattr(event, "id", None):
            claimed = await failover_watchdog.claim_dedup(f"tg:saved:{event.id}", ttl_seconds=1800)
            if not claimed:
                return

        if await chat_controls.handle_outgoing(event):
            return

        # Saved Messages admin controls + direct CSV/XLSX/XLS upload + plain product queries
        if event.chat_id == me.id:
            if event.document and event.file and event.file.name:
                fname = event.file.name.lower()
                if "r23" in fname and (fname.endswith(".xlsx") or fname.endswith(".csv")):
                    raw = await event.download_media(bytes)
                    if raw:
                        res = ingest_r23_bytes(raw, filename=event.file.name, persist=True)
                        if res.get("skipped_duplicate"):
                            await _safe_reply(event, "ℹ️ R23 fayl avval yuklangan. Qayta ishlash o'tkazib yuborildi.", is_saved=True)
                            return
                        diff = res["diff"]
                        await _safe_reply(
                            event,
                            f"✅ R23 fayl yuklandi! Jami: {res['r23_count']} ta "
                            f"(+{diff['added']} yangi, ~{diff['updated']} o'zgargan, ={diff['unchanged']} o'zgarishsiz)",
                            is_saved=True,
                        )
                    return
                if fname.endswith(".csv"):
                    raw = await event.download_media(bytes)
                    if raw:
                        dup = v6_engine.price_monitor.is_duplicate_file("FortPro", raw)
                        if dup:
                            await _safe_reply(event, "ℹ️ Bu FortPro CSV avval yuklangan (hash bir xil) — qayta ishlanmadi.", is_saved=True)
                            return
                        os.makedirs(DATA_DIR, exist_ok=True)
                        parsed = parse_fortpro_csv(raw)
                        slot = "fortpro_2.csv" if any(p.currency == "UZS" for p in parsed) else "fortpro_1.csv"
                        with open(os.path.join(DATA_DIR, slot), "wb") as f:
                            f.write(raw)
                        total_fp = load_fortpro_from_disk()
                        sync_cards_incremental(await asyncio.to_thread(cards_db.sync_from_catalog, store))
                        if active_miniapp_ctx is not None:
                            active_miniapp_ctx.bump_version()
                        d = store.last_sync_delta.get("fortpro") or {}
                        await _safe_reply(
                            event,
                            f"✅ FortPro fayl yuklandi! Jami: {total_fp} ta "
                            f"(+{d.get('added', 0)} yangi, ~{d.get('updated', 0)} o'zgargan)",
                            is_saved=True,
                        )
                    return
                if fname.endswith(".xlsx"):
                    raw = await event.download_media(bytes)
                    if raw:
                        fhash = sha256_bytes(raw)
                        age_dt = (
                            extract_iso_date(str(event.file.name or ""))
                            or extract_xlsx_date(raw)
                            or datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")
                        )
                        prev = store.cache_store.get_sync_state("age_xlsx")
                        if prev.get("file_hash") == fhash and store.by_source.get("age_xlsx"):
                            _backfill_age_xlsx_date(age_dt, filename=str(event.file.name or "age_latest.xlsx"), file_hash=fhash)
                            await _safe_reply(
                                event,
                                f"ℹ️ Age Excel avval yuklangan (hash={fhash[:10]}, sana={age_dt}). Qayta ishlash o'tkazib yuborildi.",
                                is_saved=True,
                            )
                            return
                        os.makedirs(DATA_DIR, exist_ok=True)
                        with open(os.path.join(DATA_DIR, "age_latest.xlsx"), "wb") as f:
                            f.write(raw)
                        items = parse_age_xlsx(raw, file_date=age_dt)
                        delta = store.set_source_products("age_xlsx", items, utc_now_str(), file_hash=fhash)
                        _save_age_meta(age_dt, filename=str(event.file.name or "age_latest.xlsx"), file_hash=fhash)
                        sync_cards_incremental()
                        if active_miniapp_ctx is not None:
                            active_miniapp_ctx.bump_version()
                        await _safe_reply(
                            event,
                            f"✅ Age Excel yuklandi ({age_dt})! Jami: {len(items)} ta "
                            f"(+{delta['added']} yangi, ~{delta['updated']} o'zgargan, ={delta['unchanged']} o'zgarishsiz)",
                            is_saved=True,
                        )
                    return
                if fname.endswith(".xls"):
                    raw = await event.download_media(bytes)
                    if raw:
                        res = ingest_r23_bytes(raw, filename=event.file.name, persist=True)
                        rep = res["report"]
                        diff = res["diff"]
                        c = res["counts"]
                        if res["ok"]:
                            sync_cards_incremental()
                            await _safe_reply(
                                event,
                                f"✅ R23 prays-list avtomatik yangilandi ({event.file.name})!\n"
                                f"📅 Sana: {rep['detected_date']}\n"
                                f"➕ Qo'shildi: {diff['added']} ta | 🔄 Yangilandi: {diff['updated']} ta | ➖ O'chirildi: {diff['removed']} ta\n"
                                f"📦 Jami R23: {rep['loaded_count']} ta (Mavjud: {rep['in_stock_count']} ta)\n"
                                f"⚠️ Narxsiz o'tkazib yuborildi: {rep['skipped_no_price']} ta\n"
                                f"📊 Umumiy baza: {c['total']} ta mahsulot",
                                is_saved=True,
                            )
                        else:
                            errs = rep.get("errors") or []
                            err_msg = errs[0].get("reason", "Noma'lum xato") if errs else "Fayldan mahsulot topilmadi"
                            await _safe_reply(event, f"❌ R23 XLS faylini o'qishda xato: {err_msg}", is_saved=True)
                    return

            text = (event.raw_text or "").strip()

            # Saved Messages voice test support (transcribes OGG/OPUS -> Smart Search, never executes dot-commands)
            saved_voice_fname = _extract_telethon_voice_filename(event) if not text else None
            if saved_voice_fname:
                try:
                    audio_bytes = await event.download_media(bytes)
                    if audio_bytes:
                        tr = await v6_engine.voice.transcribe_bytes(audio_bytes, filename=saved_voice_fname)
                        if not tr.get("ok"):
                            await _safe_reply(event, str(tr.get("error")), is_saved=True)
                            _record_tg_reply("saved_messages", True)
                            return
                        v_text = str(tr.get("text") or "").strip().lstrip(". ")
                        logger.info(
                            "V6 Saved Voice transcribed via %s (lang=%s, fallback=%s): %s",
                            tr.get("backend"),
                            tr.get("language") or "auto",
                            bool(tr.get("fallback_used")),
                            v_text[:100],
                        )
                        if v_text:
                            await _handle_telegram_product_query(
                                event,
                                v_text,
                                chat_id=me.id,
                                cust_name=tg_user_name or "Saved Messages",
                                cust_username=str(getattr(me, "username", "") or ""),
                                is_saved_messages=True,
                            )
                except Exception as exc:
                    logger.error("V6 Saved Voice error: %s", exc)
                    v6_engine.healing.log_event("ERROR", "smart_voice", str(exc))
                return

            if not text:
                return

            # Anti-echo guard: ignore messages sent by the bot itself into Saved Messages!
            if is_saved_bot_echo(getattr(event, "id", None), text):
                return

            # Plain product queries in Saved Messages (without leading ".") -> run unified zero-token search!
            if not text.startswith("."):
                await _handle_telegram_product_query(
                    event,
                    text,
                    chat_id=me.id,
                    cust_name=tg_user_name or "Saved Messages",
                    cust_username=str(getattr(me, "username", "") or ""),
                    is_saved_messages=True,
                )
                return

            low = text.lower()

            if low == ".bot on":
                store.auto_reply_enabled = True
                store.save_state()
                await _safe_reply(event, "✅ Avto-javob YOQILDI.", is_saved=True)
                return
            if low == ".bot off":
                store.auto_reply_enabled = False
                store.save_state()
                await _safe_reply(event, "⏸️ Avto-javob O'CHIRILDI.", is_saved=True)
                return
            if low in (".talab", ".demand"):
                day = daily_sales.window(datetime.now(TASHKENT_TZ))
                await _safe_reply(event, daily_sales.summary(v6_engine.db, day), is_saved=True)
                return
            if low == ".chats":
                dis = store.list_disabled_chats()
                if dis:
                    await _safe_reply(
                        event,
                        "🚫 Bot o'chirilgan shaxsiy chatlar:\n" + "\n".join(f"• {c}" for c in dis),
                        is_saved=True,
                    )
                else:
                    await _safe_reply(event, "✅ Hozirda o'chirilgan shaxsiy chatlar yo'q.", is_saved=True)
                return
            if low == ".voice":
                vst = v6_engine.voice.status()
                b_lines = "\n".join(f"  • {b}" for b in (vst.get("backends") or ["Tayyor emas"]))
                await _safe_reply(
                    event,
                    f"🎙 Smart Voice holati: {'FAOL ✅' if vst.get('ready') else 'SOZLANMAGAN ⚠️'}\n"
                    f"• Asosiy: {vst.get('primary_backend')}\n"
                    f"• Zaxira: {vst.get('fallback_backend')}\n"
                    f"• Backendlar:\n{b_lines}\n"
                    f"• GROQ_API_KEY: {'O‘chiq (mahalliy rejim)' if local_only() else ('Sozlangan' if vst.get('groq_configured') else 'Kiritilmagan')}\n"
                    f"• RAM: {vst.get('process_ram_mb')} MB / guard {vst.get('ram_guard_mb')} MB"
                    + (f" (bo'sh: {vst.get('container_memory_free_mb')} MB)" if vst.get("container_memory_free_mb") is not None else ""),
                    is_saved=True,
                )
                return
            if low == ".log on":
                store.admin_notify_enabled = True
                store.save_state()
                await _safe_reply(event, "✅ Admin foyda/tannarx hisobotlari YOQILDI (Saved Messages'ga keladi).", is_saved=True)
                return
            if low == ".log off":
                store.admin_notify_enabled = False
                store.save_state()
                await _safe_reply(event, "⏸️ Admin foyda/tannarx hisobotlari O'CHIRILDI.", is_saved=True)
                return
            if low in (".stats", ".tokens", ".monitor"):
                await _safe_reply(event, format_v5_stats_report(), is_saved=True)
                return
            if low in (".agents", "/agents"):
                await _safe_reply(event, agent_hub.format_telegram_summary(), is_saved=True)
                return
            if low in (".ai", ".switch") and local_only():
                count = len(ai_router.switch_status()["provider_registry"])
                audit = _switch_usage()
                await _safe_reply(
                    event,
                    f"🧠 AIDelcom V{__version__} · Yagona AI switch\n"
                    "✅ Mahalliy qidiruv, komplekt, hujjat va OCR\n"
                    "🎙 Ovoz uchun mahalliy Whisper\n"
                    f"🔒 Tashqi AI xizmatlari o‘chiq (0/{count})\n"
                    f"Bugungi jami sarf {audit['today_tokens']} token\n"
                    f"Oxirgi ishga tushishdan beri {audit['since_start_tokens']} token",
                    is_saved=True,
                )
                return
            if low in (".ai", ".switch"):
                provs = "\n".join(f"  • {p}" for p in ai_router.active_providers())
                g = api_guard.status_summary()
                binfo = get_build_info()
                await _safe_reply(
                    event,
                    f"🧠 AIDelcom V7 (v{binfo['version']} · {binfo['commit_short']}) — Smart Model Router holati:\n{provs}\n\n"
                    f"🛡️ API Guard limitlari:\n"
                    f"  • Kunlik xarajat limiti: ${g['daily_cost_used_usd']:.4f} / ${g['daily_cost_limit_usd']:.2f}\n"
                    f"  • Oylik xarajat limiti: ${g['monthly_cost_used_usd']:.4f} / ${g['monthly_cost_limit_usd']:.2f}\n"
                    f"  • Foydalanuvchi limiti: {g['user_rpm_limit']}/daq | AI: {g['user_daily_ai_limit']}/kun\n"
                    f"  • Limit tugaganda lokal Level 0 qidiruv uzluksiz ishlaydi.",
                    is_saved=True,
                )
                return
            if low in (".bot status", ".v6 status", ".status"):
                await _safe_reply(event, format_bot_status_text(), is_saved=True)
                return
            if low in (".v6 test", ".bot selftest"):
                res_st = await run_v6_live_selftest(client=client, send_telegram=False)
                await _safe_reply(event, res_st["report_text"], is_saved=True)
                return
            if low == ".sync":
                await _safe_reply(event, "🔄 Bazalar inkremental yangilanmoqda (@delcomuz, @agecomputer, FortPro, R23)...", is_saved=True)
                c = await sync_all(client)
                await _safe_reply(
                    event,
                    f"✅ Yangilandi! Jami: {c['total']} ta mahsulot\n"
                    f"{format_freshness_lines(store)}",
                    is_saved=True,
                )
                return

            # .rate, .margin, .profit today, .fresh, .ustama, .kurs, .valyuta
            cmd_reply = apply_admin_setting_command(text, store)
            if cmd_reply is not None:
                v6_engine._sync_profit_config_from_store()
                sync_cards_incremental()
                await _safe_reply(event, cmd_reply, is_saved=True)
                return

            if low == ".cards":
                st = cards_db.get_stats()
                binfo = get_build_info()
                await _safe_reply(
                    event,
                    f"🖼 AIDelcom V6 (v{binfo['version']}) — Smart Product Cards holati:\n"
                    f"• Noyob mahsulotlar: {st['total_unique_products']}\n"
                    f"• Tayyor kartochkalar: {st['ready_cards']}\n"
                    f"• Tasdiqlangan haqiqiy rasm: {st['verified_real_images']}\n"
                    f"• Rasmi topilmagan: {st['missing_images']}\n"
                    f"• Ogohlantirishlar: {st['mismatch_warnings']}\n"
                    f"• Telegram file_id keshi: {st['telegram_file_id_cached']} (hit: {st['file_id_cache_hits']})\n"
                    f"• AI tokensiz so'rovlar: {st['zero_token_queries']} (AI token: {st['ai_tokens_total']})\n"
                    f"• O'rtacha tezlik: {st['avg_response_ms']} ms\n"
                    f"• Disk / RAM: {st['cards_disk_mb']} MB / {st['server_rss_mb']} MB (tejalgan trafik: {st['traffic_saved_mb']} MB)",
                    is_saved=True,
                )
                return

            if low.startswith(".card "):
                q = text[6:].strip()
                zt = zero_search.process_message(q, session_id=str(me.id), include_admin=True, is_bot_api=False)
                if zt.mode in ("single_card", "priced_card") and zt.product:
                    await send_telethon_product_card(
                        client,
                        me.id,
                        zt.product,
                        zt.caption,
                        reply_to=event.id,
                        include_price_in_image=zt.include_price_in_image,
                        remember_saved=True,
                    )
                    if zt.admin_reply:
                        await _safe_send_saved(zt.admin_reply)
                elif zt.mode == "disambiguate":
                    await _safe_reply(event, zt.text_reply, is_saved=True)
                else:
                    await _safe_reply(event, "⚠️ Ushbu model bo'yicha kartochka topilmadi.", is_saved=True)
                return

            owner_sid = str(me.id)
            if low in (".excel", ".pdf"):
                res = await process_smart_query(low[1:], session_id=owner_sid, user_id=owner_sid, include_admin=True)
                if not await _send_export_if_requested(me.id, res):
                    await _safe_reply(event, str(res.get("reply") or "⚠️ Eksport uchun avval konfiguratsiya hisoblang."), is_saved=True)
                return
            if low.startswith(".build ") or low.startswith(".build\n"):
                q = text[6:].strip()
                if not re.search(r"(kompyuter|sborka|yig|hisobla|xisopla|pc|пк|комп)", q, re.I):
                    q = f"{q} kompyuter yig'ib ber"
                res = await process_smart_query(q, session_id=owner_sid, user_id=owner_sid, include_admin=True, record_profit=False)
                if res["should_reply"] and res["reply"]:
                    await _safe_reply(event, f"👤 Mijozga ko'rinadigan javob:\n\n{res['reply']}", is_saved=True)
                    if res.get("admin_reply"):
                        await _safe_send_saved(str(res["admin_reply"]))
                else:
                    await _safe_reply(event, f"⚠️ Konfiguratsiya topilmadi (sabab: {res.get('reason', 'nomaʼlum')}).", is_saved=True)
                return
            if low.startswith(".admin ") or low.startswith(".admin\n"):
                q = text[6:].strip()
                res = await process_smart_query(q, session_id=owner_sid, user_id=owner_sid, include_admin=True, record_profit=False)
                if res.get("admin_reply"):
                    await _safe_reply(event, str(res["admin_reply"]), is_saved=True)
                else:
                    await _safe_reply(event, f"⚠️ Topilmadi (sabab: {res.get('reason', 'topilmadi')}).", is_saved=True)
                return
            if low.startswith(".test ") or low.startswith(".test\n"):
                q = text[5:].strip()
                res = await process_smart_query(
                    q,
                    session_id=owner_sid,
                    user_id=owner_sid,
                    include_admin=True,
                    record_profit=False,
                    reply_on_no_match=True,
                )
                if res.get("is_export"):
                    await _send_export_if_requested(me.id, res)
                    return
                if res["should_reply"] and res["reply"]:
                    await _safe_reply(
                        event,
                        f"🧪 Mijozga ketadigan javob (L{res.get('router_level', 0)} | {res.get('latency_ms', 0)}ms):\n\n{res['reply']}",
                        is_saved=True,
                    )
                    if res.get("admin_reply"):
                        await _safe_send_saved(str(res["admin_reply"]))
                else:
                    await _safe_reply(event, f"🧪 Javob yuborilmaydi (sabab: {res.get('reason', 'topilmadi')}).", is_saved=True)
                return
            return

        # Track manual owner messages to customers (ignore our own auto-replies & Business Bot replies)
        if getattr(getattr(event, "message", None), "via_business_bot_id", None):
            return
        now = time.time()
        if now - last_bot_reply.get(event.chat_id, 0) > 2.5:
            last_owner_reply[event.chat_id] = now

    telegram_reply_stats["saved_messages_listener_active"] = True

    # --- Incoming Personal DM Auto-Reply (AIDelcom V6 Smart Sales Pro + Zero Token Smart Cards!) ---
    @client.on(events.NewMessage(incoming=True))
    async def on_incoming(event: events.NewMessage.Event) -> None:
        if not event.is_private or event.chat_id == me.id or is_chat_command(event.raw_text or ""):
            return
        if not failover_watchdog.can_act():
            logger.debug("Ignored incoming DM chat=%s (fail-closed lease inactive)", event.chat_id)
            return
        msg_id = getattr(event, "id", None)
        if msg_id:
            claimed = await failover_watchdog.claim_dedup(f"tg:dm:{event.chat_id}:{msg_id}", ttl_seconds=3600)
            if not claimed:
                logger.info("Skipped duplicate/unleased DM chat=%s msg_id=%s", event.chat_id, msg_id)
                return
        await chat_controls.run(event.chat_id, _reply_to_customer, event)

    async def _reply_to_customer(event: events.NewMessage.Event) -> None:
        sender = await event.get_sender()
        sender_id = getattr(sender, "id", None) or getattr(event, "sender_id", None)
        if sender_id == me.id:
            return
        if sender is not None and (getattr(sender, "bot", False) or getattr(sender, "is_self", False)):
            return

        chat_id = event.chat_id
        now = time.time()
        if OWNER_SILENCE_SECONDS > 0 and now - last_owner_reply.get(chat_id, 0) < OWNER_SILENCE_SECONDS:
            logger.info("Skipping chat %s (owner replied manually recently)", chat_id)
            return
        if now - last_bot_reply.get(chat_id, 0) < CHAT_COOLDOWN_SECONDS:
            logger.info("Skipping chat %s (cooldown)", chat_id)
            return

        sid = str(chat_id)
        cust_name = (
            f"{getattr(sender, 'first_name', '') or ''} {getattr(sender, 'last_name', '') or ''}".strip()
            if sender is not None
            else ""
        ) or str(chat_id)
        cust_username = str(getattr(sender, "username", "") or "") if sender is not None else ""
        text = (event.raw_text or "").strip()

        # === AIDelcom V6: Smart Voice (Groq Whisper primary + RAM-safe local faster-whisper fallback, UZ/RU/EN) ===
        voice_fname = _extract_telethon_voice_filename(event)
        if voice_fname and not text:
            try:
                audio_bytes = await event.download_media(bytes)
                if audio_bytes:
                    tr = await v6_engine.voice.transcribe_bytes(audio_bytes, filename=voice_fname)
                    if not tr.get("ok"):
                        last_bot_reply[chat_id] = time.time()
                        await _safe_reply(event, str(tr.get("error")), is_saved=False)
                        _record_tg_reply("dm", True)
                        return
                    text = str(tr["text"]).strip()
                    logger.info(
                        "V6 Voice transcribed chat=%s via %s (lang=%s, fallback=%s): %s",
                        chat_id,
                        tr.get("backend"),
                        tr.get("language") or "auto",
                        bool(tr.get("fallback_used")),
                        text[:100],
                    )
            except Exception as exc:
                logger.error("V6 Voice error chat=%s: %s", chat_id, exc)
                v6_engine.healing.log_event("ERROR", "smart_voice", str(exc))
                return

        # === AIDelcom V6: Smart Document, Product Photo & Holiday Media (Photo/Sticker/GIF) ===
        elif (event.document or event.photo) and not text.startswith("."):
            is_photo = bool(event.photo)
            fname = (event.file.name if event.file and event.file.name else ("photo.jpg" if is_photo else "file.bin"))
            doc_ext = fname.rsplit(".", 1)[-1].lower().strip() if "." in fname else ""
            sticker_doc = getattr(event, "sticker", None)
            is_non_doc_media = bool(
                not is_photo and (sticker_doc or getattr(event, "gif", None) or getattr(event, "video", None))
            )

            # Fast path 1: captioned holiday photo (skip download & hardware lookup completely)
            if is_photo and text:
                cap_hol = match_holiday_greeting(text)
                if cap_hol is not None:
                    last_bot_reply[chat_id] = time.time()
                    await _safe_reply(event, cap_hol[1], is_saved=False)
                    _record_tg_reply("dm", True)
                    return

            # Stickers are not product photos. Only their visible words can establish
            # an occasion, never a pack name, filename, emoji or vision classification.
            if is_non_doc_media:
                if sticker_doc is not None:
                    st_mime = str(getattr(sticker_doc, "mime_type", "") or "").lower()
                    st_size = int(getattr(sticker_doc, "size", 0) or 0)
                    st_is_static_img = (
                        (st_mime in {"image/webp", "image/png", "image/jpeg"} or doc_ext in {"webp", "png", "jpg", "jpeg"})
                        and st_size <= 1_500_000
                    )
                    st_ocr = ""
                    raw_st = None
                    try:
                        if st_is_static_img:
                            raw_st = await event.download_media(bytes)
                        elif getattr(sticker_doc, "thumbs", None):
                            raw_st = await event.download_media(bytes, thumb=-1)
                        if raw_st:
                            st_ocr = await asyncio.to_thread(extract_holiday_ocr_text, raw_st, fname, is_sticker=True)
                    except Exception as exc:
                        logger.debug("Holiday sticker OCR skipped chat=%s: %s", chat_id, exc)
                    hol_media = match_holiday_sticker_or_media(is_sticker=True, caption=text, ocr_text=st_ocr)
                    if hol_media is None:
                        return
                else:
                    hol_media = match_holiday_sticker_or_media(filename=fname, caption=text)
                if hol_media is not None:
                    last_bot_reply[chat_id] = time.time()
                    await _safe_reply(event, hol_media[1], is_saved=False)
                    _record_tg_reply("dm", True)
                    return

            is_image_media = is_photo or doc_ext in {"jpg", "jpeg", "png"}
            should_process_media = is_photo or (doc_ext in {"jpg", "jpeg", "png", "pdf", "docx", "xls", "xlsx", "csv", "txt"}) or (not text and not is_non_doc_media)
            if should_process_media:
                try:
                    raw_doc = await event.download_media(bytes)
                    if raw_doc:
                        doc_res = await asyncio.to_thread(
                            v6_engine.process_document_bytes,
                            fname,
                            raw_doc,
                            session_id=sid,
                            customer_name=cust_name,
                            caption=text,
                        )
                        if is_image_media and (doc_res.get("unrecognized_photo") or not doc_res.get("ok")):
                            # Do NOT send an awkward "model not found" message to customer for selfies/unreadable photos;
                            # notify the owner directly with the photo instead!
                            await _notify_owner_unrecognized_photo(
                                chat_id=chat_id,
                                cust_name=cust_name,
                                cust_username=cust_username,
                                caption=text,
                                reason=str(
                                    doc_res.get("notify_admin_reason")
                                    or doc_res.get("error")
                                    or "Rasmdagi model yoki tabrik aniqlanmadi"
                                ),
                                raw_bytes=raw_doc,
                                filename=fname,
                                replied_customer=False,
                            )
                            logger.info("Unrecognized photo chat=%s -> silently notified owner", chat_id)
                            return
                        if doc_res.get("ok") and doc_res.get("reply"):
                            last_bot_reply[chat_id] = time.time()
                            await _safe_reply(event, str(doc_res["reply"])[:4000], is_saved=False)
                            _record_tg_reply("dm", True)
                            if is_image_media and doc_res.get("needs_admin_review"):
                                await _notify_owner_unrecognized_photo(
                                    chat_id=chat_id,
                                    cust_name=cust_name,
                                    cust_username=cust_username,
                                    caption=text,
                                    reason=str(doc_res.get("notify_admin_reason") or "Aniq model tasdiqlanmadi"),
                                    raw_bytes=raw_doc,
                                    filename=fname,
                                    replied_customer=True,
                                )
                            return
                        elif doc_res.get("error"):
                            last_bot_reply[chat_id] = time.time()
                            await _safe_reply(event, f"📄 {doc_res['error']}", is_saved=False)
                            _record_tg_reply("dm", True)
                            return
                except Exception as exc:
                    logger.error("V6 Document error chat=%s: %s", chat_id, exc)
                    v6_engine.healing.log_event("ERROR", "smart_document", str(exc))
                    return

        if len(text) < 1:
            return

        # Strict security guard: NEVER accept or reply to admin dot-commands from strangers!
        if text.startswith(".") or is_chat_command(text):
            logger.warning("Blocked admin dot-command attempt from non-admin chat=%s: %s", event.chat_id, text[:60])
            return

        await _handle_telegram_product_query(
            event,
            text,
            chat_id=chat_id,
            cust_name=cust_name,
            cust_username=cust_username,
            is_saved_messages=False,
        )

    telegram_reply_stats["dm_listener_active"] = True
    try:
        logger.info("V7 switch token audit %s", _switch_usage())
    except Exception as exc:
        logger.warning("V7 token audit unavailable %s", type(exc).__name__)
    logger.info("V7 switch local_only=%s shared=%s external_routes=%d registry=%d",
                local_only(), _shared_switch(),
                len(ai_router._provider_chain(1)) + len(ai_router._provider_chain(2)),
                len(ai_router.switch_status()["provider_registry"]))
    try:
        gv_st = get_google_vision_status()
        logger.info(
            "Google Cloud Vision Web Detection: enabled=%s api_key=%s active_today=%s dates=%s daily_limit=%d",
            gv_st["enabled"],
            gv_st["api_key_configured"],
            gv_st["active_today"],
            gv_st["dates"],
            gv_st["daily_limit"],
        )
        pv_st = get_photo_vision_status()
        logger.info(
            "Groq Photo Vision Fallback: enabled=%s api_key=%s active_today=%s dates=%s model=%s",
            pv_st["override_enabled"],
            pv_st["api_key_configured"],
            pv_st["active_today"],
            pv_st["dates"],
            pv_st["model"],
        )
    except Exception:
        pass

    logger.info(
        "%s v%s (commit=%s) Auto-reply listener is LIVE! Listening to Personal DMs + Saved Messages...",
        binfo["product_name"],
        binfo["version"],
        binfo["commit_short"],
    )
    try:
        disconnect_task = asyncio.create_task(client.run_until_disconnected())
        stop_wait_task = asyncio.create_task(stop_event.wait())
        done, pending = await asyncio.wait(
            {disconnect_task, stop_wait_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if disconnect_task in done:
            exc = disconnect_task.exception()
            if isinstance(exc, AuthKeyDuplicatedError):
                logger.critical("AuthKeyDuplicatedError during runtime! Entering permanent fail-closed lockdown.")
                failover_watchdog.mark_auth_key_duplicated()
            elif exc is not None:
                raise exc
    finally:
        stop_event.set()
        if failover_watchdog.enabled and failover_watchdog.can_act():
            try:
                await failover_sync.push_all(force=True)
            except Exception as exc:
                logger.debug("Final failover state flush error: %s", exc)
        bg_tasks = [initial_task, sync_task, daily_1900_task, report_task, watchdog_task, state_sync_task]
        if gc_task is not None:
            bg_tasks.append(gc_task)
        for t in bg_tasks:
            t.cancel()
        await asyncio.gather(*bg_tasks, return_exceptions=True)
        if card_worker is not None:
            card_worker.stop()
        if tg_bot_runner is not None:
            tg_bot_runner.stop()
        try:
            if client.is_connected():
                await client.disconnect()
        except Exception:
            pass
        if failover_watchdog.enabled:
            await failover_watchdog.release()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
