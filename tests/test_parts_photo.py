import unittest
from v6.parts_photo import parts_reply


class PartsPhotoTest(unittest.TestCase):
    lines = ["H610M K DDR4|1", "i5 14400F|1", "DDR4 16GB 3200|1", "M2 NVMe 512GB|1"]

    def test_handwritten(self):
        reply = parts_reply(self.lines + ["RT500 ?|1", "12 cm Cyclonic|2"], vision=True)
        self.assertIn("2 dona", reply)
        self.assertIn("aniqlashtiring", reply)
        self.assertIn("Alohida videokarta", reply)

    def test_no_false_warning(self):
        self.assertNotIn("Alohida", parts_reply(self.lines + ["RTX 4060"]))
        self.assertNotIn("Alohida", parts_reply(["i5 14400", "DDR4", "SSD"]))

    def test_single_product(self):
        self.assertIsNone(parts_reply(["Grandstream", "GXP1625"]))
        self.assertIsNone(parts_reply(["DDR4 3200"] * 4))
