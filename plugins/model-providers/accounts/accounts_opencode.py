"""Named OpenCode accounts: several Console API keys, one deliberately chosen as active.

One account is one OpenCode Console API key. The active key is used for both
Hermes OpenCode providers (``opencode-zen`` pay-per-use and ``opencode-go``
subscription), so switching account switches both. That is why the shared
store keeps one section, ``opencode``, for the two provider ids.

The keys live in ``accounts_keystore``; this module keeps the old
``opencode-accounts`` function names for the commands and the profiles.

There is no automatic rotation between accounts unless the user turns it on
for OpenCode (``/keys auto opencode on``): switching is a deliberate command.
"""

from __future__ import annotations

import accounts_keystore as ks

SECTION = "opencode"
PROVIDERS = ks.POLICIES[SECTION].pool_providers  # ("opencode-zen", "opencode-go")
# Env vars the built-in providers read; they become accounts on first use.
LEGACY_ENV_VARS = ks.POLICIES[SECTION].legacy_env_vars
ENV_PREFIX = "OPENCODE_API_KEY_"

AccountError = ks.KeyError_
Account = ks.Key


def store_path():
    return ks.store_path()


def normalize_label(label: str) -> str:
    return ks.normalize_label(label)


def list_accounts() -> list[Account]:
    return ks.list_keys(SECTION)


def get_account(label: str) -> Account:
    return ks.get_key(SECTION, label)


def active_account() -> Account | None:
    return ks.active_key(SECTION)


def usable_account() -> Account | None:
    """The account requests go out on (None when none is chosen or it was deleted in Hermes)."""
    return ks.usable_active(SECTION)


def add_account(label: str, key: str) -> Account:
    """Store *key* in ``.env`` under a label. The first account becomes active."""
    return ks.add_key(SECTION, label, key)


def use_account(label: str) -> Account:
    return ks.use_key(SECTION, label)


def rename_account(old: str, new: str) -> Account:
    return ks.rename_key(SECTION, old, new)


def remove_account(label: str) -> Account:
    """Forget an account. Keys this plugin wrote are deleted from ``.env``; the
    built-in ``OPENCODE_*_API_KEY`` vars are left alone."""
    return ks.remove_key(SECTION, label)


def adopt_existing_keys() -> list[Account]:
    """Take in OpenCode keys Hermes already holds (OPENCODE_ZEN_API_KEY, OPENCODE_GO_API_KEY).

    Each new one becomes an account with its own copy of the secret, then both
    providers' pools are rebuilt from the active account (one row while
    auto-switching is off, so nothing rotates between accounts by itself).
    """
    return ks.adopt_existing_keys(SECTION)


def auto_cycle() -> bool:
    return ks.auto_cycle(SECTION)


def cycle_order() -> list[Account]:
    return ks.cycle_order(SECTION)


def _drop_pool_rows() -> int:
    return ks._drop_pool_rows(SECTION)
