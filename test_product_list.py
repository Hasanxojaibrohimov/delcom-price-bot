from catalog import CatalogStore, Product
from tempfile import TemporaryDirectory
from unittest import TestCase

class ProductListTest(TestCase):
    def test_exact_list(self):
        with TemporaryDirectory() as directory:
            store = CatalogStore(directory + "/state.json", cache_store=object())
            store.auto_reply_enabled = True
            items = ["Kingston 32GB (2×16) DDR4 3200", "DarkFlash LEO 4 Fan",
                     'Redmi A27Q 2026 27” 2K IPS 120Hz']
            query = "\n".join("• " + item for item in items)
            names = ["KINGSTON DDR3 8GB 1600", "RJ45", "DarkFlash LEO 3 Fan",
                     "Kingston 32 GB (2x16) DDR4 3200", items[2].replace("120", "100")]
            store.by_source["delcom"] = [
                Product(str(i), name, "", "", "", 100000, "UZS", "yes", "Delcom", "", "", "")
                for i, name in enumerate(names)]
            result = store.handle_query(query)
            self.assertEqual(result["matches_count"], 1)
            self.assertEqual(result["reply"].count("topilmadi"), 2)
            self.assertIn("so'm", result["reply"])
            self.assertNotIn("RJ45", result["reply"])
            self.assertNotIn("DDR3", store.format_not_found_reply(items[0], store.by_source["delcom"]))
