"""Model settings: per-model output budgets, sampling, NanoGPT provider routing and its catalog.

No network: NanoGPT's catalog and provider list are stubbed, and the settings file lives in
the test's own Hermes home.
"""

from __future__ import annotations

import os
import unittest

from _support import StoreCase

import accounts_models as models  # noqa: E402

CATALOG = {
    "minimax/minimax-m4": {"id": "minimax/minimax-m4", "name": "MiniMax M4", "context": 1_000_000, "max_output": 524_288,
                           "reasoning_efforts": ["low", "high"], "subscription": True, "pricing": {"prompt": 0.3, "completion": 1.2}},
    "minimax/minimax-m3": {"id": "minimax/minimax-m3", "name": "MiniMax M3", "context": 512_000, "max_output": 80_000,
                           "reasoning_efforts": [], "subscription": True, "pricing": {}},
    "minimax/minimax-01": {"id": "minimax/minimax-01", "name": "MiniMax 01", "context": 1_000_192, "max_output": 16_384,
                           "reasoning_efforts": [], "subscription": False, "pricing": {}},
    "small/model-32k": {"id": "small/model-32k", "name": "Small", "context": 32_768, "max_output": 32_768,
                        "reasoning_efforts": [], "subscription": False, "pricing": {}},
}


class ModelsCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.patch(models, "catalog", lambda stale_ok=True: CATALOG)
        models._settings_cache.clear()


class OutputBudgetCase(ModelsCase):
    def test_auto_follows_each_nanogpt_model_and_stays_capped(self):
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-m4"), 65_536)   # 524,288 ceiling, capped
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-01"), 16_384)   # under the cap: its own ceiling
        self.assertEqual(models.max_output("nanogpt", "small/model-32k"), 8_192)       # a quarter of a small window
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-m4:thinking"), 65_536)  # suffix falls back to the base
        self.assertEqual(models.max_output("nanogpt", "not/in-catalog"), models.UNKNOWN_MODEL_OUTPUT)
        self.assertIsNone(models.max_output("anthropic", "claude-x"))  # other providers: Hermes decides

    def test_custom_output_wins_but_never_passes_the_models_ceiling(self):
        models.save_settings("nanogpt", "minimax/minimax-m4", "model", {"max_output": 200_000})
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-m4"), 200_000)
        models.save_settings("", "", "default", {"max_output": 100_000})
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-01"), 16_384)  # lowered to its ceiling
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-m3"), 80_000)
        self.assertEqual(models.max_output("nanogpt", "minimax/minimax-m4"), 200_000)  # its own row wins

    def test_bad_values_are_refused(self):
        for values in ({"max_output": 10}, {"max_output": "lots"}, {"sampling": {"temperature": 3}},
                       {"sampling": {"top_k": 1.5}}, {"sampling": {"warmth": 1}}):
            with self.assertRaises(models.SettingsError):
                models.save_settings("nanogpt", "minimax/minimax-m4", "model", values)
        with self.assertRaises(models.SettingsError):
            models.save_settings("", "", "everything", {})


class RequestCase(ModelsCase):
    def test_default_sends_nothing(self):
        self.assertIsNone(models.apply_to_request({"model": "m", "messages": []}, provider="nanogpt",
                                                  model="minimax/minimax-m4", api_mode="chat_completions"))
        self.assertIsNone(models.request_middleware(request={"model": "m"}, provider="openai", model="gpt", api_mode="chat_completions"))

    def test_sampling_lands_where_each_api_takes_it(self):
        self.patch(models, "_rejects_temperature", lambda provider, model: False)
        models.save_settings("", "", "default", {"sampling": {"temperature": 0.7, "top_k": 40, "min_p": 0.05, "seed": 7}})
        out = models.apply_to_request({"model": "m", "extra_body": {"provider": {"order": ["x"]}}},
                                      provider="nanogpt", model="minimax/minimax-m4", api_mode="chat_completions")
        self.assertEqual((out["temperature"], out["seed"]), (0.7, 7))
        self.assertEqual(out["extra_body"], {"provider": {"order": ["x"]}, "top_k": 40, "min_p": 0.05})
        claude = models.apply_to_request({"model": "c", "max_tokens": 1000}, provider="anthropic", model="claude-x",
                                         api_mode="anthropic_messages")
        self.assertEqual((claude["temperature"], claude["top_k"]), (0.7, 40))
        self.assertNotIn("min_p", claude)
        self.assertNotIn("seed", claude)

    def test_custom_output_reaches_other_providers_through_the_hook(self):
        models.save_settings("openrouter", "x/y", "model", {"max_output": 4096})
        out = models.apply_to_request({"model": "x/y", "max_completion_tokens": 999}, provider="openrouter", model="x/y",
                                      api_mode="chat_completions")
        self.assertEqual(out["max_completion_tokens"], 4096)
        self.assertNotIn("max_tokens", out)
        codex = models.apply_to_request({"model": "x/y"}, provider="openrouter", model="x/y", api_mode="codex_responses")
        self.assertEqual(codex["max_output_tokens"], 4096)
        # NanoGPT's budget is set by its profile (get_max_tokens), not by the request hook.
        models.save_settings("nanogpt", "minimax/minimax-m4", "model", {"max_output": 4096})
        self.assertIsNone(models.apply_to_request({"model": "m"}, provider="nanogpt", model="minimax/minimax-m4",
                                                  api_mode="chat_completions"))

    def test_every_model_temperature_skips_models_that_refuse_one(self):
        self.patch(models, "_rejects_temperature", lambda provider, model: model == "gpt-reasoner")
        models.save_settings("", "", "default", {"sampling": {"temperature": 0.2, "top_p": 0.9, "seed": 1}})
        out = models.apply_to_request({"model": "gpt-reasoner"}, provider="openai", model="gpt-reasoner", api_mode="chat_completions")
        self.assertNotIn("temperature", out)
        self.assertNotIn("top_p", out)
        self.assertEqual(out["seed"], 1)
        models.save_settings("openai", "gpt-reasoner", "model", {"sampling": {"temperature": 1.0}})
        out = models.apply_to_request({"model": "gpt-reasoner"}, provider="openai", model="gpt-reasoner", api_mode="chat_completions")
        self.assertEqual(out["temperature"], 1.0)  # set for this model on purpose: sent

    def test_middleware_wraps_the_request_and_never_raises(self):
        models.save_settings("", "", "default", {"sampling": {"temperature": 0.5}})
        result = models.request_middleware(request={"model": "m"}, provider="groq", model="m", api_mode="chat_completions")
        self.assertEqual(result["request"]["temperature"], 0.5)
        self.assertEqual(result["source"], "accounts")
        self.patch(models, "apply_to_request", lambda *a, **k: 1 / 0)
        self.assertIsNone(models.request_middleware(request={"model": "m"}, provider="groq", model="m"))


class RoutingCase(ModelsCase):
    def test_auto_sends_no_provider_and_a_choice_is_soft_unless_strict(self):
        self.assertIsNone(models.nanogpt_routing("minimax/minimax-m4"))
        models.save_settings("nanogpt", "minimax/minimax-m4", "model", {"nanogpt_provider": {"id": "novita"}})
        self.assertEqual(models.nanogpt_routing("minimax/minimax-m4"), {"order": ["novita"]})
        models.save_settings("nanogpt", "minimax/minimax-m4", "model", {"nanogpt_provider": {"id": "novita", "strict": True}})
        self.assertEqual(models.nanogpt_routing("minimax/minimax-m4"), {"only": ["novita"], "allow_fallbacks": False})
        self.assertIsNone(models.nanogpt_routing("minimax/minimax-m3"))  # per model only
        with self.assertRaises(models.SettingsError):
            models.save_settings("nanogpt", "m", "model", {"nanogpt_provider": {"id": "has space"}})

    def test_a_provider_choice_is_only_kept_for_nanogpt_models(self):
        row = models.save_settings("openrouter", "x/y", "model", {"nanogpt_provider": {"id": "novita"}})
        self.assertEqual(row, {})

    def test_provider_list_is_parsed_and_cached(self):
        calls = []
        payload = {"supportsProviderSelection": True, "defaultPrice": {"inputPer1kTokens": 0.0005, "outputPer1kTokens": 0.0026},
                   "providers": [{"provider": "novita", "available": True, "maxInputTokens": 262144, "maxOutputTokens": 131072,
                                  "pricing": {"inputPer1kTokens": 0.0006, "outputPer1kTokens": 0.003}, "tps": 41.5,
                                  "uptime": {"uptimePct": 99.2}, "quantization": "fp8"},
                                 {"provider": "moonshot", "available": False}]}
        self.patch(models, "_get_json", lambda url, timeout: calls.append(url) or payload)
        models._providers_mem.clear()
        result = models.nanogpt_providers("moonshotai/kimi-k2.6")
        self.assertTrue(result["supported"])
        self.assertEqual(calls, ["https://api.nano-gpt.com/api/models/moonshotai%2Fkimi-k2.6/providers"])
        novita = result["providers"][0]
        self.assertEqual((novita["input_per_m"], novita["output_per_m"], novita["max_output"]), (0.6, 3.0, 131072))
        self.assertFalse(result["providers"][1]["available"])
        models.nanogpt_providers("moonshotai/kimi-k2.6")
        self.assertEqual(len(calls), 1)  # cached


class CatalogCase(StoreCase):
    def test_catalog_rows_are_indexed_with_aliases(self):
        rows = models._index({"data": [
            {"id": "minimax/minimax-m2", "aliases": ["MiniMax-M2"], "context_length": 200000, "max_output_tokens": 131072,
             "capabilities": {"reasoning": True, "vision": False, "tool_calling": True}, "reasoning_efforts": ["low"],
             "pricing": {"prompt": 0.17, "completion": 1.53}, "subscription": {"included": True}},
            {"id": 5}, "junk"]})
        self.assertEqual(rows["MiniMax-M2"], rows["minimax/minimax-m2"])
        self.assertEqual(rows["minimax/minimax-m2"]["context"], 200000)
        self.assertTrue(rows["minimax/minimax-m2"]["subscription"])

    def test_a_failed_refresh_keeps_the_old_copy(self):
        self.patch(models, "_get_json", lambda url, timeout: (_ for _ in ()).throw(OSError("offline")))
        self.assertFalse(models.refresh_catalog())


class RealHermesCase(StoreCase):
    """Against Hermes's own config writer and session store in the test's home: fakes hid two bugs here."""

    def setUp(self):
        super().setUp()
        try:
            import hermes_cli.config as config
        except Exception:
            self.skipTest("Hermes is not importable")
        self.config = config
        old = os.environ.get("HERMES_HOME")
        self.addCleanup(lambda: os.environ.update(HERMES_HOME=old) if old else os.environ.pop("HERMES_HOME", None))
        os.environ["HERMES_HOME"] = str(self.home)
        self.path = config.get_config_path()
        self.assertEqual(self.path.resolve().parent, self.home.resolve())  # never the real one
        self.path.write_text("# my note\nmodel:\n  provider: nanogpt\n  default: a/b\nmodel_overrides:\n  nanogpt:\n"
                             "    other/model:\n      supports_tools: true\n", encoding="utf-8")

    def overrides(self):
        return self.config.load_config().get("model_overrides") or {}

    def test_custom_context_is_written_and_auto_really_removes_it(self):
        models.set_context_override("nanogpt", "minimax/minimax-m4.1", 400_000)
        self.assertEqual(self.overrides()["nanogpt"]["minimax/minimax-m4.1"], {"context_window": 400_000})
        self.assertEqual(models.context_override("nanogpt", "minimax/minimax-m4.1"), 400_000)
        models.set_context_override("nanogpt", "MiniMax/minimax-m4.1", None)
        self.assertIsNone(models.context_override("nanogpt", "minimax/minimax-m4.1"))
        self.assertEqual(self.overrides(), {"nanogpt": {"other/model": {"supports_tools": True}}})
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# my note", text)
        self.assertIn("default: a/b", text)
        with self.assertRaises(models.SettingsError):
            models.set_context_override("nanogpt", "m", 500)

    def test_overview_lists_every_model_with_its_own_settings(self):
        models._settings_cache.clear()
        models.save_settings("nanogpt", "z/one", "model", {"max_output": 5000, "sampling": {"temperature": 0.3}})
        models.save_settings("", "", "default", {"sampling": {"top_p": 0.9}})
        models.set_context_override("nanogpt", "z/one", 200_000)
        models.set_context_override("groq", "a/two", 64_000)
        self.assertEqual(models.customised(), [
            {"provider": "groq", "model": "a/two", "context_window": 64_000},
            {"provider": "nanogpt", "model": "z/one", "max_output": 5000, "sampling": {"temperature": 0.3},
             "context_window": 200_000}])


if __name__ == "__main__":
    unittest.main()
