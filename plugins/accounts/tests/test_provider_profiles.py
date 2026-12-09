"""The profiles the model-provider half registers, driven through Hermes's own hooks.

This imports ``plugins/model-providers/accounts/__init__.py`` against the
Hermes ``providers`` package, with ``register_provider`` replaced by a
recorder so the real registry is left alone. It checks what Hermes sees: ids,
display names and env vars are the old ones, and NanoGPT / OpenCode never put
more than the active key in a pool (so Hermes cannot rotate them) unless the
user turned auto-switching on.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _support import PROVIDER_DIR, StoreCase, keystore

import accounts_nanogpt as nanogpt  # noqa: E402

try:
    import providers  # Hermes
except Exception:  # pragma: no cover - only without a Hermes install
    providers = None

PROFILES: dict = {}
KINDS = {"sk-sub": "subscription", "sk-sub2": "subscription", "sk-pay": "paygo"}
SPENT = dict(status_code=429, error_code="", message="Insufficient credits", body=None, model="m")
# Importing the plugin fills these module-level tables; other test files must not inherit them.
_SAVED_TABLES = (dict(keystore.LEGACY_ENV_VARS), dict(keystore.ENV_MIRROR))


def tearDownModule():
    for table, saved in zip((keystore.LEGACY_ENV_VARS, keystore.ENV_MIRROR), _SAVED_TABLES):
        table.clear()
        table.update(saved)


def setUpModule():
    if providers is None:
        raise unittest.SkipTest("Hermes's providers package is not importable")
    with tempfile.TemporaryDirectory() as home, \
            mock.patch.object(keystore, "_home", lambda: Path(home)), \
            mock.patch.object(keystore, "_write_secret", lambda *a: None), \
            mock.patch.object(keystore, "_delete_secret", lambda *a: None), \
            mock.patch.object(providers, "register_provider", lambda p: PROFILES.__setitem__(p.name, p)):
        keystore._migration_checked.clear()
        name = "_accounts_provider_plugin_under_test"
        spec = importlib.util.spec_from_file_location(
            name, PROVIDER_DIR / "__init__.py", submodule_search_locations=[str(PROVIDER_DIR)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)


class ProfileCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.patch(nanogpt, "detect_kind", lambda key: KINDS.get(key, "unknown"))

    def seed(self, name):
        return PROFILES[name].seed_pool_credentials(suppressed_sources=frozenset(), explicitly_configured=True)

    def classify(self, name):
        return PROFILES[name].classify_api_error(object(), **SPENT)

    def test_ids_names_and_env_vars_are_unchanged(self):
        expected = {"nanogpt": "NanoGPT", "opencode-free": "OpenCode Free", "groq": "Groq",
                    "modelscope": "ModelScope", "tokenharbor": "Token Harbor"}
        for name, display in expected.items():
            self.assertEqual(PROFILES[name].display_name, display)
        self.assertEqual(tuple(PROFILES["nanogpt"].env_vars), ("NANOGPT_API_KEY", "HERMES_CUSTOM_NANOGPT_API_KEY"))
        self.assertEqual(tuple(PROFILES["nanogpt"].aliases), ("nano-gpt", "nano_gpt"))
        self.assertEqual(tuple(PROFILES["groq"].env_vars), ("GROQ_API_KEY",))
        self.assertEqual(tuple(PROFILES["opencode-free"].aliases), ("oc-free",))
        self.assertIn("big-pickle", PROFILES["opencode-free"].fallback_models)
        self.assertEqual(PROFILES["nanogpt"].base_url, nanogpt.BASE_URL)
        for name in ("opencode-zen", "opencode-go"):
            self.assertIn(name, PROFILES)
            self.assertTrue(type(PROFILES[name]).__name__.startswith("Switchable"))

    def test_nanogpt_never_auto_switches_by_default(self):
        for label, key in (("sub", "sk-sub"), ("sub2", "sk-sub2"), ("paygo", "sk-pay")):
            nanogpt.add_account(label, key)
        self.assertEqual(PROFILES["nanogpt"].resolve_api_key_secret(), ("sk-sub", "NANOGPT_API_KEY_SUB"))
        # One pool row, the active key: it is what lists NanoGPT in the model pickers,
        # and with nothing else in the pool there is nothing to rotate to.
        self.assertEqual([(r["label"], r["source"]) for r in self.seed("nanogpt")], [("sub", "env:NANOGPT_API_KEY_SUB")])
        self.assertIsNone(self.classify("nanogpt"))

    def test_nanogpt_with_auto_on_pools_only_subscription_keys(self):
        for label, key in (("sub", "sk-sub"), ("sub2", "sk-sub2"), ("paygo", "sk-pay")):
            nanogpt.add_account(label, key)
        keystore.set_auto_cycle("nanogpt", True)
        self.assertEqual([row["label"] for row in self.seed("nanogpt")], ["sub", "sub2"])
        self.assertEqual(self.classify("nanogpt"), {"reason": "billing", "should_rotate_credential": True})

    def test_opencode_providers_share_the_account_and_never_auto_switch(self):
        keystore.add_key("opencode", "personal", "oc-personal-key")
        keystore.add_key("opencode", "work", "oc-work-key")
        keystore.use_key("opencode-go", "work")
        for name in ("opencode-zen", "opencode-go"):
            self.assertEqual(PROFILES[name].resolve_api_key_secret(), ("oc-work-key", "OPENCODE_API_KEY_WORK"))
            self.assertEqual([r["label"] for r in self.seed(name)], ["work"])  # the active account only
            self.assertIsNone(self.classify(name))

    def test_free_providers_cycle_and_leave_a_spent_key(self):
        keystore.add_key("groq", "a", "gq-key-a")
        keystore.add_key("groq", "b", "gq-key-b")
        self.assertEqual([row["label"] for row in self.seed("groq")], ["a", "b"])
        self.assertEqual(self.classify("groq"), {"reason": "billing", "should_rotate_credential": True})
        keystore.set_auto_cycle("groq", False)
        self.assertEqual([row["label"] for row in self.seed("groq")], ["a"])
        self.assertIsNone(self.classify("groq"))


    def test_saved_paid_keys_with_none_chosen_stop_resolution(self):
        # Hermes's own var may hold a key the user removed: it must not be used instead.
        self.env["NANOGPT_API_KEY"] = "sk-removed"
        keystore.add_key("nanogpt", "sub", "sk-sub", {"kind": "subscription"})
        keystore.add_key("nanogpt", "pay", "sk-pay", {"kind": "paygo"})
        keystore.remove_key("nanogpt", "key")
        keystore.remove_key("nanogpt", "sub")
        self.assertEqual(PROFILES["nanogpt"].resolve_api_key_secret(), keystore.NO_ACTIVE_KEY)
        self.assertEqual(self.seed("nanogpt"), [])
        keystore.add_key("opencode", "a", "oc-a")
        keystore.add_key("opencode", "b", "oc-b")
        keystore.add_key("opencode", "c", "oc-c")
        keystore.remove_key("opencode", "a")
        for name in ("opencode-zen", "opencode-go"):
            self.assertEqual(PROFILES[name].resolve_api_key_secret(), keystore.NO_ACTIVE_KEY)

    def test_nanogpt_limits_and_routing_come_from_its_catalog_and_model_settings(self):
        import accounts_models as models

        catalog = {"deepseek/deepseek-v4.1-flash-1017:thinking": {
            "id": "deepseek/deepseek-v4.1-flash-1017:thinking", "context": 1_048_576, "max_output": 393_216,
            "reasoning_efforts": ["low", "medium", "high"]}}
        self.patch(models, "catalog", lambda stale_ok=True: catalog)
        models._settings_cache.clear()
        profile, mid = PROFILES["nanogpt"], "deepseek/deepseek-v4.1-flash-1017:thinking"
        self.assertEqual(profile.get_model_context_length(mid), 1_048_576)  # Hermes's table says 128K
        self.assertIsNone(profile.get_model_context_length("community/unknown-model"))
        self.assertEqual(profile.get_max_tokens(mid), 65_536)
        self.assertEqual(profile.implicit_max_output_tokens(model=mid), 65_536)
        self.assertEqual(profile.get_max_tokens("community/unknown-model"), models.UNKNOWN_MODEL_OUTPUT)
        self.assertEqual(profile.supported_reasoning_efforts(mid), ("low", "medium", "high"))
        self.assertIsNone(profile.supported_reasoning_efforts("community/unknown-model"))
        self.assertNotIn("provider", profile.build_extra_body(model=mid))  # Auto: NanoGPT chooses
        models.save_settings("nanogpt", mid, "model", {"max_output": 120_000, "nanogpt_provider": {"id": "deepinfra", "strict": True}})
        self.assertEqual(profile.get_max_tokens(mid), 120_000)
        self.assertEqual(profile.build_extra_body(model=mid)["provider"], {"only": ["deepinfra"], "allow_fallbacks": False})
        self.assertEqual(profile.models_dev_id, "nano-gpt")

    def test_nanogpt_gets_hermes_reasoning_effort_clamped_to_the_model(self):
        import accounts_models as models

        catalog = {"deepseek/x": {"id": "deepseek/x", "reasoning_efforts": ["none", "low", "high", "max"], "reasoning": True},
                   "opus/y": {"id": "opus/y", "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"], "reasoning": True},
                   "plain/z": {"id": "plain/z", "reasoning_efforts": [], "reasoning": False}}
        self.patch(models, "catalog", lambda stale_ok=True: catalog)
        top = lambda model, rc: PROFILES["nanogpt"].build_api_kwargs_extras(reasoning_config=rc, model=model)[1]
        self.assertEqual(top("deepseek/x", None), {})                                   # unset: the model's default
        self.assertEqual(top("deepseek/x", {"enabled": True, "effort": "max"}), {"reasoning_effort": "max"})
        self.assertEqual(top("deepseek/x", {"enabled": True, "effort": "medium"}), {"reasoning_effort": "low"})  # never up
        self.assertEqual(top("deepseek/x", {"enabled": False}), {"reasoning_effort": "none"})
        self.assertEqual(top("opus/y", {"enabled": False}), {})                          # cannot be turned off
        self.assertEqual(top("plain/z", {"enabled": True, "effort": "high"}), {})        # no reasoning to set
        self.assertEqual(top("unknown/w", {"enabled": True, "effort": "high"}), {"reasoning_effort": "high"})

    def test_gemini_is_wrapped_however_hermes_ships_it(self):
        if "gemini" in PROFILES:  # an older Hermes: plugins/model-providers/google
            keystore.add_key("gemini", "a", "g-key-a")
            self.assertEqual(PROFILES["gemini"].resolve_api_key_secret(), ("g-key-a", "GEMINI_API_KEY_A"))
            return
        # Hermes installs Google as its own plugin (plugins/google), loaded after this one: its
        # registration of "gemini" is wrapped as it happens.
        from providers.base import ProviderProfile

        module = sys.modules["_accounts_provider_plugin_under_test"]
        self.assertIn("gemini", module._late_pending)
        self.assertEqual(keystore.LEGACY_ENV_VARS["gemini"], ("GOOGLE_API_KEY", "GEMINI_API_KEY"))
        got = []
        self.patch(module._late_register, "original", got.append)
        module._late_register(ProviderProfile(name="gemini", env_vars=("GOOGLE_API_KEY", "GEMINI_API_KEY"),
                                              base_url="https://example.invalid", auth_type="api_key"))
        self.assertIsInstance(got[0], module._SwitchableKeys)
        keystore.add_key("gemini", "a", "g-key-a")
        self.assertEqual(got[0].resolve_api_key_secret(), ("g-key-a", "GEMINI_API_KEY_A"))
        other = ProviderProfile(name="google-ai-ultra", base_url="https://example.invalid", auth_type="oauth")
        module._late_register(other)
        self.assertIs(got[1], other)  # anything else passes through untouched

if __name__ == "__main__":
    unittest.main()
