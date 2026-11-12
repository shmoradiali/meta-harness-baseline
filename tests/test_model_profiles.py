"""Changing a model identity updates effective pricing without rewriting the workflow file."""
from pathlib import Path
import tempfile
import unittest

import runtime
import workflow


class ModelProfileTests(unittest.TestCase):
    def load(self, model, extra=""):
        text = ("version: 2\nmodels:\n  base_model:\n    backend: codex\n    command: [codex]\n"
                f"    model: {model}\n    effort: max\n    web_search: disabled\n" + extra)
        return workflow.load(Path(tempfile.gettempdir()) / "model-profile.yaml", text=text)[0]

    def test_one_model_field_changes_prices_and_cached_token_weight(self):
        luna = self.load("gpt-6-luna")
        sol = self.load("gpt-6.1-sol")
        astra = self.load("gpt-6-astra")
        expected = [(luna, (0.1, 0.01, 0.125, 0.5), 0.1),
                    (sol, (2.0, 0.1, 2.5, 10.0), 0.05),
                    (astra, (10.0, 1.0, 12.5, 50.0), 0.1)]
        for loaded, prices, cached in expected:
            with self.subTest(model=loaded.models["base_model"]["model"]):
                entry = loaded.models["base_model"]
                self.assertEqual(tuple(entry[key] for key in workflow.PRICES), prices)
                self.assertEqual(entry["effort"], "max")
                self.assertAlmostEqual(runtime.token_weights(entry)["cached_input"], cached)
                self.assertFalse(set(workflow.PRICES) & set(loaded.data["models"]["base_model"]))
                defaults = dict(workflow.defaults_used(loaded))
                self.assertEqual(tuple(defaults[f"models.base_model.{key}"] for key in workflow.PRICES), prices)
                warnings = []
                workflow.check_model(loaded, lambda text, path: warnings.append(text),
                                     "base_model", loaded.data["models"]["base_model"], False, True)
                self.assertFalse([text for text in warnings if "price_" in text], warnings)

    def test_explicit_price_overrides_remain_effective(self):
        loaded = self.load("gpt-6.1-sol", "    price_input: 4\n")
        self.assertEqual(loaded.models["base_model"]["price_input"], 4)
        self.assertEqual(loaded.models["base_model"]["price_cached_input"], 0.1)
        self.assertNotIn("models.base_model.price_input", dict(workflow.defaults_used(loaded)))

    def test_an_unregistered_model_requires_explicit_prices(self):
        loaded = self.load("custom-model")
        warnings = []
        workflow.check_model(loaded, lambda text, path: warnings.append(text),
                             "base_model", loaded.models["base_model"], False, True)
        price_warnings = [text for text in warnings if "no registered price" in text]
        self.assertEqual(len(price_warnings), 4)
        self.assertTrue(all("set all four price_* values" in text for text in price_warnings))
        self.assertFalse(set(workflow.PRICES) & set(loaded.models["base_model"]))


if __name__ == "__main__":
    unittest.main()
