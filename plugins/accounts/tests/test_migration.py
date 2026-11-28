"""The one-time move from the three old stores to plugin-data/accounts/keys.json.

The fixtures in ``fixtures/plugin-data`` are written in each old plugin's exact
format (provider-keys, nanogpt-accounts, opencode-accounts). The migration
must keep labels, active choices, auto/skip flags, NanoGPT kinds and env var
names, never touch the old files or .env, and run once.
"""

from __future__ import annotations

import json
import shutil
import unittest
from importlib import import_module
from pathlib import Path

from _support import StoreCase, keystore

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "plugin-data"
OLD_FILES = ("provider-keys/keys.json", "nanogpt-accounts/accounts.json", "opencode-accounts/accounts.json")
SECRETS = {
    "GROQ_API_KEY_A": "gq-secret-aaaa", "GROQ_API_KEY_B": "gq-secret-bbbb", "GROQ_API_KEY_PAID": "gq-secret-paid",
    "OPENROUTER_API_KEY_MAIN": "or-secret-main", "OPENROUTER_API_KEY_FREE": "or-secret-free",
    "NANOGPT_API_KEY": "nano-secret-sub", "HERMES_CUSTOM_NANOGPT_API_KEY": "nano-secret-paygo",
    "NANOGPT_API_KEY_WORK": "nano-secret-work", "OPENCODE_ZEN_API_KEY": "oc-secret-main",
    "OPENCODE_API_KEY_WORK": "oc-secret-work",
}


class MigrationCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.data_dir = self.home / "plugin-data"
        self.env.update(SECRETS)
        self.writes: list[str] = []
        # Any .env write or delete during migration would be a bug: record them all.
        self.patch(keystore, "_write_secret", lambda name, value: self.writes.append(f"write {name}"))
        self.patch(keystore, "_delete_secret", lambda name: self.writes.append(f"delete {name}"))

    def install(self, *names: str) -> dict[str, bytes]:
        """Copy the chosen old-store fixtures into the test home; return their bytes."""
        snapshot = {}
        for relative in names:
            target = self.data_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FIXTURES / relative, target)
            snapshot[relative] = target.read_bytes()
        return snapshot

    def test_all_three_old_stores_become_one(self):
        before = self.install(*OLD_FILES)
        self.assertEqual(keystore.providers_with_keys(), ["groq", "nanogpt", "opencode", "openrouter"])

        groq = {k.label: k for k in keystore.list_keys("groq")}
        self.assertEqual({label: k.env_var for label, k in groq.items()},
                         {"a": "GROQ_API_KEY_A", "b": "GROQ_API_KEY_B", "paid": "GROQ_API_KEY_PAID"})
        self.assertEqual(keystore.active_key("groq").label, "b")
        self.assertTrue(groq["paid"].skip)
        self.assertFalse(keystore.auto_cycle("groq"))
        self.assertFalse(keystore.auto_cycle("cerebras"))  # a section with only a flag keeps it
        self.assertTrue(keystore.auto_cycle("openrouter"))  # never set: the free default
        self.assertEqual(keystore.active_key("openrouter").secret, "or-secret-main")
        self.assertTrue(keystore.show_paid())

        nano = {k.label: k for k in keystore.list_keys("nanogpt")}
        self.assertEqual({label: (k.env_var, k.kind) for label, k in nano.items()}, {
            "paygo": ("HERMES_CUSTOM_NANOGPT_API_KEY", "paygo"),
            "sub": ("NANOGPT_API_KEY", "subscription"),
            "work": ("NANOGPT_API_KEY_WORK", "mixed"),
        })
        self.assertEqual(keystore.active_key("nanogpt").label, "sub")
        self.assertFalse(keystore.auto_cycle("nanogpt"))

        # One OpenCode account serves both provider ids.
        for provider in ("opencode", "opencode-zen", "opencode-go"):
            self.assertEqual(keystore.active_key(provider).env_var, "OPENCODE_API_KEY_WORK")
        self.assertEqual([k.label for k in keystore.list_keys("opencode")], ["main", "work"])
        self.assertFalse(keystore.auto_cycle("opencode-zen"))

        stored = keystore.store_path().read_text(encoding="utf-8")
        self.assertEqual(json.loads(stored)["migrated_from"], ["provider-keys", "nanogpt-accounts", "opencode-accounts"])
        self.assertFalse(any(secret in stored for secret in SECRETS.values()))
        for relative, content in before.items():  # the old files are the backup
            self.assertEqual((self.data_dir / relative).read_bytes(), content, relative)
        self.assertEqual(self.writes, [])  # .env untouched
        self.assertEqual(keystore.store_path(), self.data_dir / "accounts" / "keys.json")

    def test_runs_once_and_never_overwrites_the_new_store(self):
        self.install(*OLD_FILES)
        self.assertTrue(keystore.ensure_migrated())
        keystore.use_key("nanogpt", "work")
        keystore.set_auto_cycle("groq", True)
        # A new process (fresh caches) with the old files still there changes nothing.
        keystore._cache.clear()
        keystore._migration_checked.clear()
        self.assertFalse(keystore.ensure_migrated())
        self.assertEqual(keystore.active_key("nanogpt").label, "work")
        self.assertTrue(keystore.auto_cycle("groq"))

    def test_nothing_to_migrate_writes_nothing(self):
        self.assertEqual(keystore.providers_with_keys(), [])
        self.assertFalse(keystore.store_path().exists())
        self.assertIsNone(keystore.migrated_store(self.data_dir))

    def test_whichever_old_stores_exist_and_a_broken_one_is_skipped(self):
        self.install("nanogpt-accounts/accounts.json")
        broken = self.data_dir / "provider-keys" / "keys.json"
        broken.parent.mkdir(parents=True)
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual(keystore.providers_with_keys(), ["nanogpt"])
        self.assertEqual(json.loads(keystore.store_path().read_text(encoding="utf-8"))["migrated_from"],
                         ["nanogpt-accounts"])
        self.assertEqual(broken.read_text(encoding="utf-8"), "{not json")

    def test_commands_work_on_the_migrated_store_without_readopting(self):
        self.install(*OLD_FILES)
        nanogpt_commands = import_module("accounts.nanogpt_commands")
        opencode_commands = import_module("accounts.opencode_commands")
        listing = nanogpt_commands.slash("")
        self.assertIn("* sub", listing)
        self.assertNotIn("Imported from .env", listing)  # NANOGPT_API_KEY is already an account
        self.assertIn("now uses 'main'", opencode_commands.slash("use main"))
        self.assertEqual(keystore.active_key("opencode-go").label, "main")
        keys_listing = self.keys_commands.slash("")
        self.assertIn("groq   [auto-cycle off]", keys_listing)
        self.assertIn("(skipped by auto-cycle)", keys_listing)
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
