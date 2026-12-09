"""Named NanoGPT accounts: several API keys, one deliberately chosen as active.

The keys live in the shared store (``accounts_keystore``, section ``nanogpt``);
this module keeps the NanoGPT-specific parts the old ``nanogpt-accounts``
plugin had: billing kinds, the base URL a kind can use, and the usage/balance
checks. Its function names are the old ones so the commands and the provider
profile read as before.

There is no automatic failover between accounts unless the user turns it on
for NanoGPT (``/keys auto nanogpt on``), and even then only subscription-only
keys are ever switched to. A subscription key that runs out of quota fails
loudly instead of silently spending a Pay As You Go balance.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

import accounts_keystore as ks

PROVIDER = "nanogpt"
API_ROOT = "https://api.nano-gpt.com/api"
BASE_URL = f"{API_ROOT}/v1"
SUBSCRIPTION_BASE_URL = f"{API_ROOT}/subscription/v1"
USER_AGENT = "HermesAgent-nanogpt-accounts/2.0"

# Env vars the provider has always read; they become accounts on first use.
LEGACY_ENV_VARS = ks.POLICIES[PROVIDER].legacy_env_vars
ENV_PREFIX = "NANOGPT_API_KEY_"

KIND_SUBSCRIPTION = "subscription"  # key may only spend the subscription
KIND_PAYGO = "paygo"                # no active subscription: balance only
KIND_MIXED = "mixed"                # subscription first, balance allowed
KIND_UNKNOWN = "unknown"
KINDS = (KIND_SUBSCRIPTION, KIND_PAYGO, KIND_MIXED, KIND_UNKNOWN)

# One exception and one row type for every provider, so `/keys` and `/nanogpt`
# catch the same errors.
AccountError = ks.KeyError_
Account = ks.Key


def store_path():
    return ks.store_path()


def normalize_label(label: str) -> str:
    return ks.normalize_label(label)


def list_accounts() -> list[Account]:
    return ks.list_keys(PROVIDER)


def get_account(label: str) -> Account:
    return ks.get_key(PROVIDER, label)


def active_account() -> Account | None:
    return ks.active_key(PROVIDER)


def usable_account() -> Account | None:
    """The account requests go out on (None when none is chosen or it was deleted in Hermes)."""
    return ks.usable_active(PROVIDER)


def account_for_key(key: str) -> Account | None:
    return ks.key_for_secret(PROVIDER, key)


def add_account(label: str, key: str, *, kind: str | None = None) -> Account:
    """Store *key* in ``.env`` under a label. The first account becomes active.

    The kind is detected from NanoGPT's usage endpoint unless given.
    """
    return ks.add_key(PROVIDER, label, key, meta={"kind": kind} if kind in KINDS else None)


def use_account(label: str) -> Account:
    return ks.use_key(PROVIDER, label)


def rename_account(old: str, new: str) -> Account:
    return ks.rename_key(PROVIDER, old, new)


def remove_account(label: str) -> Account:
    """Forget an account. Keys this plugin wrote are deleted from ``.env``; the
    original ``NANOGPT_API_KEY`` style vars are left alone (other plugins read them)."""
    return ks.remove_key(PROVIDER, label)


def set_kind(label: str, kind: str) -> Account:
    account = get_account(label)
    if kind not in KINDS:
        raise AccountError(f"Kind must be one of: {', '.join(KINDS)}.")
    return ks.set_meta(PROVIDER, account.label, kind=kind)


def adopt_existing_keys() -> list[Account]:
    """Take in keys Hermes already holds (NANOGPT_API_KEY, HERMES_CUSTOM_NANOGPT_API_KEY).

    Each new one becomes an account with its own copy of the secret, so deleting
    the key in Hermes's provider settings later does not empty the account. The
    pool is then rebuilt from the active account (see accounts_keystore.adopt_existing_keys).
    """
    return ks.adopt_existing_keys(PROVIDER)


def auto_cycle() -> bool:
    return ks.auto_cycle(PROVIDER)


def cycle_order() -> list[Account]:
    return ks.cycle_order(PROVIDER)


# ── Key-store hooks (named in accounts_keystore.POLICIES) ─────────────────────


def adopt_entry(key: str) -> tuple[str, dict]:
    """Label and row fields for a key adopted from a legacy env var.

    Adoption runs unasked (at load, and before add/rename/remove), so it never
    contacts NanoGPT: the kind stays unknown until the user checks the key's quota
    (``hermes nanogpt status`` or "Check quota"), which records it. An unknown key
    is never switched to automatically, so it cannot spend a balance by surprise.
    """
    return "key", {"kind": KIND_UNKNOWN}


def meta_for_new_key(key: str) -> dict:
    return {"kind": detect_kind(key)}


def _suggest_label(kind: str) -> str:
    return {KIND_SUBSCRIPTION: "sub", KIND_PAYGO: "paygo", KIND_MIXED: "sub"}.get(kind, "key")


def _drop_pool_rows() -> int:
    return ks._drop_pool_rows(PROVIDER)


# ── NanoGPT account API ───────────────────────────────────────────────────────


def _request(url: str, key: str, *, method: str = "GET", timeout: float = 4.0) -> Any:
    request = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    request.add_header("Authorization", f"Bearer {key}")
    request.add_header("x-api-key", key)
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
        return json.loads(response.read().decode("utf-8"))


def subscription_usage(key: str, *, timeout: float = 4.0) -> dict | None:
    try:
        data = _request(f"{SUBSCRIPTION_BASE_URL}/usage", key, timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def balance(key: str, *, timeout: float = 4.0) -> dict | None:
    try:
        data = _request(f"{API_ROOT}/check-balance", key, method="POST", timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def kind_from_usage(usage: dict | None) -> str:
    if not isinstance(usage, dict):
        return KIND_UNKNOWN
    if not usage.get("active"):
        return KIND_PAYGO
    routing = usage.get("routing") if isinstance(usage.get("routing"), dict) else {}
    # The key's own billing setting, when NanoGPT reports it, is the direct answer.
    mode = str(routing.get("billingMode") or "").lower()
    if mode in ("payg_only", "paygo_only", "paid_only"):
        return KIND_PAYGO
    if mode == "subscription_only":
        return KIND_SUBSCRIPTION
    if mode == "both":
        return KIND_MIXED
    allows_balance = routing.get("paidSpendPolicyAllowsBalance")
    if allows_balance is False:
        return KIND_SUBSCRIPTION
    # A key set to bill the balance even though subscription quota is left is a
    # Pay As You Go key that happens to live on a subscribed account.
    if routing.get("recommendedMode") == "paygo" and routing.get("subscriptionQuotaAvailable") is not False:
        return KIND_PAYGO
    if allows_balance is True:
        return KIND_MIXED
    return KIND_UNKNOWN


def detect_kind(key: str) -> str:
    return kind_from_usage(subscription_usage(key))


def models_base_url(kind: str) -> str:
    """Catalog that matches what the key can actually be billed for."""
    return SUBSCRIPTION_BASE_URL if kind == KIND_SUBSCRIPTION else BASE_URL
