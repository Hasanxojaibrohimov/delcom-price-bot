import concurrent.futures
import unittest
from failover_lease import Lease, TTL, QUARANTINE


class TestLease(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.lease = Lease(lambda: self.now, quarantine=0)

    def test_exclusive(self):
        self.assertTrue(self.lease.apply('acquire', 'railway')['granted'])
        self.assertFalse(self.lease.apply('acquire', 'northflank')['granted'])

    def test_expiry(self):
        a = self.lease.apply('acquire', 'railway')
        self.now = TTL
        self.assertTrue(self.lease.apply('acquire', 'northflank')['granted'])
        self.assertFalse(self.lease.apply('renew', 'railway', a['token'])['granted'])

    def test_renewal(self):
        a = self.lease.apply('acquire', 'railway')
        self.now = TTL - 1
        self.assertFalse(self.lease.apply('renew', 'railway', 'invalid')['granted'])
        self.assertTrue(self.lease.apply('renew', 'railway', a['token'])['granted'])
        self.now = TTL + 1
        self.assertFalse(self.lease.apply('acquire', 'northflank')['granted'])

    def test_quarantine(self):
        lease = Lease(lambda: self.now)
        self.assertFalse(lease.apply('acquire', 'northflank')['granted'])
        self.now = QUARANTINE
        self.assertTrue(lease.apply('acquire', 'northflank')['granted'])

    def test_concurrent(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda n: self.lease.apply('acquire', str(n)), range(20)))
        self.assertEqual(sum(r['granted'] for r in results), 1)


if __name__ == '__main__':
    unittest.main()
