"""Opt-in shop news for direct bot chats only. Never use a Telethon session."""
import asyncio
import logging
import sqlite3
import time
from datetime import datetime, timezone, timedelta

log = logging.getLogger(__name__)
UZ = timezone(timedelta(hours=5))


def button(text, data):
    return {"text": text, "callback_data": "news:" + data}


def snapshot(row):
    if not row or not row.get("in_stock"):
        return None
    price = int(row.get("price_uzs") or 0)
    name = str(row.get("display_name") or "").strip()[:180]
    pid = str(row.get("product_id") or "")
    if not name or price <= 0 or not pid or len(pid.encode()) > 56:
        return None
    photo = str(row.get("original_image_url") or "")
    if not row.get("is_ready_verified") or not photo.startswith("https://"):
        photo = ""
    return pid, name, price, photo


class Promotions:
    def __init__(self, runner, owner, path):
        self.runner, self.owner = runner, owner
        self.db = sqlite3.connect(path, timeout=3)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS seen(pid TEXT PRIMARY KEY, price INTEGER);
        CREATE TABLE IF NOT EXISTS subs(uid INTEGER PRIMARY KEY, since INTEGER);
        CREATE TABLE IF NOT EXISTS draft(
          id INTEGER PRIMARY KEY, pid TEXT, name TEXT, price INTEGER, photo TEXT,
          kind TEXT, note TEXT DEFAULT '', rev INTEGER DEFAULT 1,
          state TEXT DEFAULT 'pending', notified INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS queue(
          id INTEGER, uid INTEGER, status TEXT DEFAULT 'waiting', PRIMARY KEY(id,uid));
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        """)
        self.sql = self.db.execute
        self.next_scan = 0
        self.next_send = 0

    def scan(self, rows):
        current = {r[0]: r for r in map(snapshot, rows) if r}
        if not current:
            return
        known = dict(self.sql("SELECT pid,price FROM seen"))
        with self.db:
            for pid, item in current.items():
                before = known.get(pid)
                if before == item[2]:
                    continue
                self.sql("INSERT OR REPLACE INTO seen VALUES(?,?)", (pid,item[2]))
                if not known or (before and before < item[2]):
                    continue
                kind = "Narx tushdi" if before else "Yangi mahsulot"
                self.sql("UPDATE draft SET state='stale' WHERE pid=? AND state IN ('pending','approved')",(pid,))
                self.sql("INSERT INTO draft(pid,name,price,photo,kind) VALUES(?,?,?,?,?)", (*item,kind))

    def fresh(self, d):
        return snapshot(self.runner.cards_db.get_by_id(d["pid"])) == tuple(d[k] for k in ("pid","name","price","photo"))

    async def post(self, api, uid, text, rows=None, photo=""):
        payload = {"chat_id":uid,"text":text}
        if rows:
            payload["reply_markup"] = {"inline_keyboard":rows}
        if photo:
            result = await api("sendPhoto", {**{k:v for k,v in payload.items() if k!="text"},
                                            "photo":photo,"caption":text})
            if not result or result.get("ok") or result.get("error_code") != 400:
                return result or {}
        return await api("sendMessage",payload) or {}

    async def card(self, api, d, uid=None):
        key = f"{d['id']}:{d['rev']}"
        text = f"DELCOM · {d['kind']}\n{d['name']}\n{d['price']:,} so‘m".replace(",", " ")
        if d["note"]:
            text += "\n\n" + d["note"]
        if uid is None:
            count = self.sql("SELECT count(*) FROM subs").fetchone()[0]
            text = f"Qoralama #{d['id']} · {count} obunachi\n\n" + text
            rows = [[button("Yuborish","send:"+key),button("Tahrirlash","edit:"+key)],
                    [button("Bekor qilish","cancel:"+key)]]
        else:
            rows = [[{"text":"Buyurtma berish","callback_data":"order:"+d["pid"]},
                     {"text":"Batafsil","callback_data":"specs:"+d["pid"]}],
                    [button("Obunani bekor qilish","off")]]
        return await self.post(api, uid or self.owner, text, rows, d["photo"])

    async def handle(self, api, update):
        cb = update.get("callback_query") or {}
        msg = cb.get("message") or update.get("message") or {}
        data = cb.get("data","")
        text = (msg.get("text") or "").strip()
        if text == "/start news":
            text = "/news"
        cmd = text.split(" ",1)[0].split("@")[0].lower()
        if cb and not data.startswith("news:"):
            return False
        if not cb and cmd not in ("/news","/unnews","/ads","/adedit"):
            return False
        chat = msg.get("chat") or {}
        uid = ((cb or msg).get("from") or {}).get("id")
        if not uid or uid != chat.get("id") or chat.get("type") != "private" or msg.get("business_connection_id"):
            return True
        if cb:
            await api("answerCallbackQuery",{"callback_query_id":cb["id"]})
        parts = data.split(":")[1:] if cb else [cmd]
        op = parts[0]
        if op == "/news":
            await self.post(api,uid,"DELCOM yangi tovarlar va narx pasayishlari haqida xabar beradi. Chiqish uchun /unnews.",
                            [[button("Obuna bo‘lish","on"),button("Obunadan chiqish","off")]])
        elif op in ("on","off","/unnews"):
            with self.db:
                if op == "on":
                    self.sql("INSERT OR IGNORE INTO subs VALUES(?,?)",(uid,int(time.time())))
                else:
                    self.sql("DELETE FROM subs WHERE uid=?",(uid,))
                    self.sql("UPDATE queue SET status='excluded' WHERE uid=? AND status='waiting'",(uid,))
            await self.post(api,uid,"Obuna yoqildi. /unnews" if op=="on" else "Obuna bekor qilindi.")
        elif uid == self.owner:
            await self.admin(api,parts,text)
        return True

    async def admin(self, api, parts, text):
        op = parts[0]
        if op == "/ads":
            d = self.sql("SELECT * FROM draft WHERE state='pending' ORDER BY notified,id LIMIT 1").fetchone()
            if d:
                await self.card(api,d)
            else:
                await self.post(api,self.owner,"Qoralama yo‘q.")
            return
        if op == "/adedit":
            fields = text.split(maxsplit=3)
            if len(fields)!=4 or len(fields[3])>250:
                await self.post(api,self.owner,"/adedit ID VERSIYA izoh (250 belgigacha)")
                return
            parts = fields[:3]
        if len(parts)!=3 or op not in ("send","edit","cancel","/adedit"):
            return
        d = self.sql("SELECT * FROM draft WHERE id=? AND rev=? AND state='pending'",tuple(parts[1:])).fetchone()
        if not d:
            await self.post(api,self.owner,"Bu tugma eskirgan. /ads")
            return
        key = (d["id"],)
        if op=="edit":
            await self.post(api,self.owner,f"Izohni quyidagicha yozing\n/adedit {d['id']} {d['rev']} Yangi izoh")
            return
        with self.db:
            if op=="cancel":
                self.sql("UPDATE draft SET state='cancelled' WHERE id=?",key)
                note="Bekor qilindi."
            elif not self.fresh(d):
                self.sql("UPDATE draft SET state='stale' WHERE id=?",key)
                note="Tovar o‘zgargan yoki qolmagan. Yuborilmadi."
            elif op=="/adedit":
                self.sql("UPDATE draft SET note=?, rev=rev+1, notified=1 WHERE id=?",(fields[3],*key))
                note=None
            else:
                n=self.sql("INSERT INTO queue(id,uid) SELECT ?,uid FROM subs",key).rowcount
                if n:
                    self.sql("UPDATE draft SET state='approved' WHERE id=?",key)
                note=f"Navbatga qo‘shildi — {n}." if n else "Obunachi yo‘q. Qoralama saqlandi."
        if note:
            await self.post(api,self.owner,note)
        else:
            await self.card(api,self.sql("SELECT * FROM draft WHERE id=?",key).fetchone())

    async def tick(self,api,now):
        if not self.runner.store.auto_reply_enabled or not self.runner.active:
            return
        if now>=self.next_scan:
            self.next_scan=now+300
            rows=await asyncio.to_thread(self.runner.cards_db.list_all_for_search,check_files=True)
            if not self.runner.active or not self.runner._lease_allows_telegram():
                return
            self.scan(rows)
        local=datetime.fromtimestamp(now,UZ)
        slot=local.strftime("%Y%m%d%H")
        if local.hour in (10,15,19) and not self.sql("SELECT 1 FROM meta WHERE k='slot' AND v=?",(slot,)).fetchone():
            preferred="Narx tushdi" if local.hour==15 else "Yangi mahsulot"
            d=self.sql("SELECT * FROM draft WHERE state='pending' AND notified=0 ORDER BY kind=? DESC,id LIMIT 1",(preferred,)).fetchone()
            if d:
                with self.db:
                    if not self.fresh(d):
                        self.sql("UPDATE draft SET state='stale' WHERE id=?",(d["id"],))
                        return
                    self.sql("INSERT OR REPLACE INTO meta VALUES('slot',?)",(slot,))
                    self.sql("UPDATE draft SET notified=1 WHERE id=?",(d["id"],))
                await self.card(api,d)
        if not self.runner.active or not self.runner._lease_allows_telegram() or now<self.next_send:
            return
        row=self.sql("""SELECT d.*,q.uid FROM draft d JOIN queue q ON d.id=q.id
          JOIN subs s ON s.uid=q.uid WHERE d.state='approved' AND q.status='waiting'
          ORDER BY d.id,q.uid LIMIT 1""").fetchone()
        if not row:
            return
        uid=row["uid"]
        with self.db:
            if not self.fresh(row):
                self.sql("UPDATE draft SET state='stale' WHERE id=?",(row["id"],))
                return
            status="excluded" if self.runner.store.is_chat_disabled(uid) else "attempted"
            self.sql("UPDATE queue SET status=? WHERE id=? AND uid=?",(status,row["id"],uid))
        if status=="excluded":
            return
        result=await self.card(api,row,uid)
        status="sent" if result.get("ok") else "failed"
        if result.get("error_code")==429:
            status="waiting"
            self.next_send=time.time()+max(2,int((result.get("parameters") or {}).get("retry_after",30)))
        with self.db:
            if result.get("error_code")==403:
                self.sql("DELETE FROM subs WHERE uid=?",(uid,))
                self.sql("UPDATE queue SET status='excluded' WHERE uid=? AND status='waiting'",(uid,))
            self.sql("UPDATE queue SET status=? WHERE id=? AND uid=? AND status='attempted'",(status,row["id"],uid))

    async def run(self, api):
        while True:
            try:
                if self.runner.active and self.runner._lease_allows_telegram():
                    await self.tick(api,time.time())
            except Exception:
                log.exception("News worker paused")
                await asyncio.sleep(30)
            await asyncio.sleep(1)
