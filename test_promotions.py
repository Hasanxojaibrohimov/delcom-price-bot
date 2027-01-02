import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from datetime import datetime
from promotions import Promotions, UZ


class TestNews(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.api=AsyncMock(return_value={"ok":True})
        self.items={"a":dict(product_id="a",display_name="A",price_uzs=200,in_stock=True)}
        self.owner=101
        self.runbot=NS(active=True,_lease_allows_telegram=lambda:True,cards_db=NS(get_by_id=self.items.get),
                       store=NS(auto_reply_enabled=True,is_chat_disabled=lambda uid:False))
        self.p=Promotions(self.runbot,self.owner,":memory:")
        self.addCleanup(self.p.db.close)
        self.p.scan(self.items.values())
        self.assertEqual(self.p.sql("select count(*) from draft").fetchone()[0],0)
        self.items["b"]=dict(self.items["a"],product_id="b",display_name="B")
        self.p.scan(self.items.values())
        self.p.next_scan=1e12
        self.now=datetime(2027,1,1,10,0,tzinfo=UZ).timestamp()

    async def act(self,uid,data):
        msg={"chat":{"id":uid,"type":"private"},"from":{"id":uid},"text":data}
        u={"message":msg} if data.startswith("/") else {"callback_query":{
            "id":"cb","from":msg["from"],"data":"news:"+data,"message":msg}}
        await self.p.handle(self.api,u)

    def state(self):
        return self.p.sql("select state from draft where id=1").fetchone()[0]

    async def test_owner_revision_consent(self):
        await self.act(2,"/news")
        await self.act(3,"on")
        await self.act(2,"send:1:1")
        await self.act(101,"/adedit 1 1 Bugun")
        await self.act(101,"send:1:1")
        self.assertEqual(self.state(),"pending")
        await self.act(101,"send:1:2")
        await self.act(101,"send:1:2")
        self.api.reset_mock()
        await self.p.tick(self.api,self.now)
        await self.p.tick(self.api,self.now)
        self.api.assert_awaited_once()
        out=self.api.await_args.args[1]
        self.assertEqual(out["chat_id"],3)
        self.assertIn("Bugun",out["text"])

    async def test_stop(self):
        await self.act(3,"on")
        await self.act(101,"send:1:1")
        await self.act(3,"/unnews")
        await self.act(3,"on")
        self.api.reset_mock()
        await self.p.tick(self.api,self.now)
        self.api.assert_not_awaited()

    async def test_zero_price(self):
        await self.act(3,"on")
        await self.act(101,"send:1:1")
        self.items["b"]["price_uzs"]=0
        self.api.reset_mock()
        await self.p.tick(self.api,self.now)
        self.assertEqual(self.state(),"stale")
        self.api.assert_not_awaited()

    async def test_cancel(self):
        await self.act(101,"cancel:1:1")
        await self.act(101,"send:1:1")
        self.assertEqual(self.state(),"cancelled")

    async def test_slot_and_price_drop(self):
        self.items["a"]["price_uzs"]=150
        self.p.scan(self.items.values())
        self.p.scan(self.items.values())
        self.assertEqual(self.p.sql("select count(*) from draft").fetchone()[0],2)
        await self.p.tick(self.api,self.now)
        await self.p.tick(self.api,self.now+1)
        self.api.assert_awaited_once()
        self.assertEqual(self.api.await_args.args[1]["chat_id"],101)
        await self.p.tick(self.api,self.now+18000)
        self.assertIn("Narx tushdi",self.api.await_args.args[1]["text"])

    async def test_closed_chat(self):
        await self.act(3,"on")
        await self.act(101,"send:1:1")
        self.runbot.store.is_chat_disabled=lambda uid:True
        self.api.reset_mock()
        await self.p.tick(self.api,self.now)
        self.api.assert_not_awaited()

    async def test_out_of_stock(self):
        self.items["b"]["in_stock"]=False
        await self.act(101,"send:1:1")
        self.assertEqual(self.state(),"stale")

    async def test_telegram_business_is_not_consent(self):
        msg={"chat":{"type":"private","id":3},"business_connection_id":"test","from":{"id":3}}
        await self.p.handle(self.api,{"callback_query":{"message":msg,"from":{"id":3},"data":"news:on"}})
        self.assertFalse(self.p.sql("select * from subs").fetchall())

    async def test_stop_after_rate_limit(self):
        await self.act(3,"on")
        await self.act(101,"send:1:1")
        self.api.return_value={"ok":False,"error_code":429,"parameters":{"retry_after":5}}
        await self.p.tick(self.api,self.now)
        await self.act(3,"off")
        self.api.reset_mock()
        await self.p.tick(self.api,self.now+600)
        self.api.assert_not_awaited()

    async def test_photo_fallback(self):
        self.api.side_effect=[{"error_code":400},{"ok":True}]
        await self.p.post(self.api,3,"hello",photo="https://example.org/item.png")
        self.assertEqual([c.args[0] for c in self.api.await_args_list],["sendPhoto","sendMessage"])

    async def test_real_poll_dispatch(self):
        import ast, asyncio, aiohttp, os, logging, tempfile
        from pathlib import Path
        from unittest.mock import patch
        src=ast.parse(Path(__file__).with_name("tg_bot_api.py").read_text())
        node=next(x for x in src.body if isinstance(x,ast.ClassDef) and x.name=="TelegramBotAPIRunner")
        scope=dict(asyncio=asyncio,aiohttp=aiohttp,os=os,logger=logging.getLogger(),ALLOWED_UPDATES=["message"])
        exec("from __future__ import annotations\n"+ast.unparse(node),scope)
        cls=scope["TelegramBotAPIRunner"]
        for username in ("AiDelcom_bot","other_bot"):
            runner=cls.__new__(cls)
            runner.failover_watchdog=None
            runner.store=NS(auto_reply_enabled=False)
            runner._offset=0
            runner._get_token=lambda:"fake"
            runner._handle_message=AsyncMock()
            runner._api_call=AsyncMock()
            async def fake(session,token,method,payload=None):
                if method=="getMe":
                    return {"ok":True,"result":{"username":username,"id":42}}
                if method=="sendMessage":
                    return {"ok":True}
                if runner._offset:
                    raise asyncio.CancelledError
                return {"ok":True,"result":[{"update_id":1,"message":{
                    "from":{"id":33},"text":"/start news","chat":{"id":33,"type":"private"}}}]}
            runner._api_call.side_effect=fake
            with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,DATA_DIR=temp,PROMO_OWNER_ID="101"):
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(runner._poll_loop(),2)
                methods=[c.args[2] for c in runner._api_call.await_args_list]
                self.assertEqual("sendMessage" in methods, username=="AiDelcom_bot")
                self.assertEqual(runner._handle_message.await_count,int(username=="other_bot"))
