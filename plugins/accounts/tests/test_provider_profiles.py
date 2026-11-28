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
        self.assertEqual(self.seed("nanogpt"), [])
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
            self.assertEqual(self.seed(name), [])
            self.assertIsNone(self.classify(name))

    def test_free_providers_cycle_and_leave_a_spent_key(self):
        keystore.add_key("groq", "a", "gq-key-a")
        keystore.add_key("groq", "b", "gq-key-b")
        self.assertEqual([row["label"] for row in self.seed("groq")], ["a", "b"])
        self.assertEqual(self.classify("groq"), {"reason": "billing", "should_rotate_credential": True})
        keystore.set_auto_cycle("groq", False)
        self.assertEqual([row["label"] for row in self.seed("groq")], ["a"])
        self.assertIsNone(self.classify("groq"))


if __name__ == "__main__":
    unittest.main()
