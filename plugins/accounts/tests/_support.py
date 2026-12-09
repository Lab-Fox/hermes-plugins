"""Shared test harness: puts both plugin halves on the path and stubs Hermes's seams.

Hermes itself is not needed for the store tests: home, .env, the credential
pool and the model-list refresh are replaced, so nothing here can touch a real
Hermes home, write a real .env or call a provider.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from importlib import import_module
from pathlib import Path

PLUGINS = Path(__file__).resolve().parents[2]
PROVIDER_DIR = PLUGINS / "model-providers" / "accounts"
for _path in (PROVIDER_DIR, PLUGINS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import accounts_keystore as keystore  # noqa: E402


class StoreCase(unittest.TestCase):
    """A fresh Hermes home per test, an in-memory .env and a recorded pool."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env: dict[str, str] = {}
        self.dropped: list[str] = []
        self.patch(keystore, "_home", lambda: self.home)
        self.patch(keystore, "read_secret", lambda name: self.env.get(name, ""))
        self.patch(keystore, "_write_secret", self.env.__setitem__)
        self.patch(keystore, "_delete_secret", lambda name: self.env.pop(name, None))
        self.patch(keystore, "_drop_pool_rows", lambda provider: self.dropped.append(provider) or 0)
        # Hermes's suppression list (what a delete in its provider settings records): in memory.
        self.suppressed: set[tuple[str, str]] = set()
        self.patch(keystore, "_is_suppressed", lambda name, env: (name, env) in self.suppressed)
        self.patch(keystore, "_in_dotenv", lambda name: self.env.get(name, ""))
        self.foreign_dropped: list[str] = []
        self.patch(keystore, "_drop_foreign_rows", lambda provider: self.foreign_dropped.append(provider) or 0)
        keystore._cache.clear()
        keystore._migration_checked.clear()
        # The real refresh asks Hermes to re-fetch model lists over the network.
        self.patch(self.keys_commands, "_refresh_catalogs", lambda names: None)

    @property
    def keys_commands(self):
        return import_module("accounts.keys_commands")

    @property
    def pool_drops(self) -> int:
        return len(self.dropped)

    def patch(self, target, name, value):
        original = getattr(target, name)
        setattr(target, name, value)
        self.addCleanup(setattr, target, name, original)
