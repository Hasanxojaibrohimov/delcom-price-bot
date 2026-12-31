import base64
import gzip
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from catalog import CatalogStore, Product, TASHKENT_TZ
from product_cards_db import ProductCardsDB
from v6 import daily_sales as daily
from v6.db import V6Database
from v6.supplier_snapshots import load_darian, newest_fortpro


class SalesOperations(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = V6Database(folder.name + "/v6.db")
        daily.setup(self.db)
        self.store = CatalogStore(folder.name + "/state.json")
        self.cards = ProductCardsDB(folder.name + "/cards.db", folder.name + "/cards")

    def test_monitors_and_newest_stock(self):
        today = datetime.now(TASHKENT_TZ).date().isoformat()
        data = dict(date=today,confirmed=today,items=[
            [f"E153-{i}", f"Monitor A{i}", "Demo", f"A{i}", 10+i] for i in range(74)])
        blob = base64.b64encode(gzip.compress(json.dumps(data).encode())).decode()
        with patch.dict(os.environ, DARIAN_E153_GZ=blob):
            load_darian(self.store,today)
            load_darian(self.store,today)
        self.assertEqual(len(self.store.fresh_products()),74)
        self.assertEqual(self.store.counts()["darian"],74)
        f = '2025-01-01\nНаименование;Склад;Цена\nTest A55;2;100'.encode('cp1251')
        new = f.replace(b'2025-01-01',b'2025-05-01')
        self.assertEqual(newest_fortpro([new,f]),[new])

    def test_verified_queue(self):
        item = Product("X","LG monitor 27GN800","LG","27GN800","",99,"USD","2","Delcom","Opt","2026-12-31","")
        self.store.set_source_products("delcom",[item],"now")
        self.cards.sync_from_catalog(self.store)
        pid = self.cards.list_pending()[0]["product_id"]
        self.cards.mark_missing_image(pid)
        self.assertEqual(self.cards.retry_missing(now=10)[0]["product_id"],pid)
        self.assertFalse(self.cards.retry_missing(now=11))
        self.cards.flag_wrong_image(pid)
        self.assertFalse(self.cards.retry_missing(now=1000000))

    async def test_daily_demand_and_quota(self):
        before = datetime(2027,1,2,18,58,tzinfo=TASHKENT_TZ)
        send = AsyncMock()
        self.assertFalse(await daily.send_if_due(self.db,send,before))
        with self.db.conn() as conn:
            for _ in range(2):
                daily.count_request(conn,'x','LG monitor 27GN800 +998 90 123 45 67',before)
        self.assertTrue(await daily.send_if_due(self.db,send,before+timedelta(minutes=3)))
        self.assertFalse(await daily.send_if_due(self.db,send,before+timedelta(minutes=4)))
        self.assertIn('2 marta',send.await_args.args[0])
        self.assertNotIn('998',send.await_args.args[0])
        self.assertTrue(daily.claim_photo(self.db,1,before))
        self.assertFalse(daily.claim_photo(self.db,1,before))
        self.assertTrue(daily.claim_photo(self.db,1,before+timedelta(days=1)))
