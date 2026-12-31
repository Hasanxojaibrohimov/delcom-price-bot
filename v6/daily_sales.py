"""Daily owner-only demand counts and persisted local processing limits."""
import asyncio
import logging
import re
from datetime import datetime, timedelta

from v6.db import TASHKENT_TZ

log = logging.getLogger(__name__)


def setup(db):
    with db.conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS demand_window (
                end_day TEXT NOT NULL, model_key TEXT NOT NULL, label TEXT NOT NULL,
                hits INTEGER NOT NULL, PRIMARY KEY(end_day, model_key)
            );
            CREATE TABLE IF NOT EXISTS demand_receipt (
                end_day TEXT PRIMARY KEY, sent INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS local_photo_budget (
                day TEXT PRIMARY KEY, used INTEGER NOT NULL
            );
        """)


def window(now):
    local = now.astimezone(TASHKENT_TZ)
    return (local.date() + timedelta(days=int(local.hour >= 19))).isoformat()


def count_request(conn, key, label, now):
    label = re.sub(r'https?://\S+|@\S+|\+?\d[\d ()-]{7,}\d', '', label, flags=re.I)
    label = " ".join(label.split())[:76]
    if len(label) < 3:
        return
    conn.execute("""INSERT INTO demand_window VALUES (?,?,?,1)
        ON CONFLICT(end_day,model_key) DO UPDATE SET hits=hits+1""", (window(now), key, label))


def claim_photo(db, limit=100, now=None):
    day = (now or datetime.now(TASHKENT_TZ)).astimezone(TASHKENT_TZ).date().isoformat()
    if limit <= 0:
        return False
    with db.conn() as conn:
        return conn.execute("""INSERT INTO local_photo_budget VALUES (?,1)
            ON CONFLICT(day) DO UPDATE SET used=used+1 WHERE used < ?""", (day,limit)).rowcount == 1


def summary(db, end_day):
    with db.conn() as conn:
        rows = conn.execute("""SELECT label,hits FROM demand_window
            WHERE end_day=? ORDER BY hits DESC,label LIMIT 10""", (end_day,)).fetchall()
        hits = conn.execute("SELECT sum(hits) FROM demand_window WHERE end_day=?", (end_day,)).fetchone()[0] or 0
    body = [f"📊 DELCOM · Topilmagan mahsulotlar · {end_day} 19:00 gacha",
            f"So‘rovlar soni — {hits}"]
    body.extend(f"{i}. {row[0]} — {row[1]} marta" for i,row in enumerate(rows,1))
    return "\n".join(body)


async def send_if_due(db, send, now):
    day = now.astimezone(TASHKENT_TZ).date()
    if now.astimezone(TASHKENT_TZ).hour < 19:
        day -= timedelta(days=1)
    end = day.isoformat()
    with db.conn() as conn:
        # First boot starts a new reporting window. Never report earlier days as zero.
        if not conn.execute("SELECT 1 FROM demand_receipt LIMIT 1").fetchone():
            conn.execute("INSERT OR IGNORE INTO demand_receipt VALUES (?,1)", (end,))
            return False
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM demand_receipt WHERE end_day=?", (end,)).fetchone():
            return False
        conn.execute("INSERT INTO demand_receipt VALUES (?,0)", (end,))
    try:
        await send(summary(db,end))
    except Exception:
        with db.conn() as conn:
            conn.execute("DELETE FROM demand_receipt WHERE end_day=? AND sent=0", (end,))
        raise
    with db.conn() as conn:
        conn.execute("UPDATE demand_receipt SET sent=1 WHERE end_day=?", (end,))
        conn.execute("DELETE FROM demand_window WHERE end_day < ?", ((day-timedelta(days=31)).isoformat(),))
    log.info("Owner demand report delivered for %s", end)
    return True


async def owner_loop(db, send):
    log.info("Owner demand report enabled at 19:00 Asia/Tashkent")
    while True:
        try:
            await send_if_due(db,send,datetime.now(TASHKENT_TZ))
        except Exception as exc:
            log.warning("Owner report deferred: %s", type(exc).__name__)
        await asyncio.sleep(45)
