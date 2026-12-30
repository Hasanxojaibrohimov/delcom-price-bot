import unittest
from v6.free_model_pool import select_free_models, free_litellm_model

class FreeModelPoolTests(unittest.TestCase):
    def model(self, name, prompt="0", completion="0", **extra):
        return {"id":name,"pricing":{"prompt":prompt,"completion":completion,**extra}}

    def test_cap(self):
        self.assertEqual(len(select_free_models({"data":[self.model(f"x/{i}:free") for i in range(150)]})),100)

    def test_prices_and_variant(self):
        rows=[self.model("x/a:free"),self.model("x/b:free",completion="0.01"),self.model("x/c"),self.model("x/d:free",request="0.1"),{"id":"x/e:free","pricing":{}},self.model("x/a:free")]
        self.assertEqual(select_free_models({"data":rows}),["x/a:free"])

    def test_paid_sdk_route_blocked(self):
        self.assertIsNone(free_litellm_model("openrouter","x/paid"))
        self.assertIsNone(free_litellm_model("openai","gpt-4o"))
        self.assertEqual(free_litellm_model("openrouter","openrouter/free"),"openrouter/openrouter/free")
