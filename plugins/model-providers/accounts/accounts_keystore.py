"""Named API keys per provider, one deliberately chosen as active.

The one key store behind every provider the accounts plugin handles: the
free-tier providers (and built-ins such as NVIDIA and OpenRouter), NanoGPT, and
OpenCode (one account shared by ``opencode-zen`` and ``opencode-go``).

Secrets stay in ``<hermes home>/.env`` under the env var names they always had;
this module records only which env var each label points at, which label is
active, and per-key metadata such as the NanoGPT billing kind, in
``<hermes home>/plugin-data/accounts/keys.json`` (no key material)::

    {"version": 2, "show_paid": false,
     "providers": {"<section>": {"active": "<label>", "auto": true,
                                 "keys": {"<label>": {"env": "VAR", "skip": true, "kind": "..."}}}}}

``auto`` is only written once the user sets it. Until then the provider's
policy decides (``POLICIES``): free providers move to the next key on a limit,
NanoGPT and OpenCode never do, because they are paid and their old plugins were
manual-only by design.

The first time the store is read and ``keys.json`` does not exist, it is built
from the three stores it replaced (see ``migrated_store``). Those files are
never modified or deleted: they are the backup.

A provider with no saved keys is left exactly as Hermes ships it.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

STORE_VERSION = 2
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_lock = threading.RLock()
_cache: dict[str, tuple[tuple, dict]] = {}
# Store paths whose migration has been settled in this process (done, or nothing to migrate).
_migration_checked: set[str] = set()

# provider -> env vars Hermes itself reads for it (filled in by the provider plugin).
LEGACY_ENV_VARS: dict[str, tuple[str, ...]] = {}

# provider -> the env var Hermes itself checks to decide the provider is set up
# (model picker, "explicitly configured" checks, OpenRouter's key lookup). The
# active key is copied into it on every switch; saved keys each keep their own
# separate var, so nothing is lost when the copy is overwritten. Only the
# free-tier providers use this: NanoGPT and OpenCode resolve the active key
# themselves.
ENV_MIRROR: dict[str, str] = {}


@dataclass(frozen=True)
class Policy:
    """How one key-store section behaves where providers differ."""

    # Set for the account-style providers: errors keep their old wording
    # ("No NanoGPT account named ...") so commands mean what they meant before.
    display: str = ""
    # Whether Hermes may move to the next key on a limit before the user chose.
    auto_default: bool = True
    # Hermes provider ids fed by this section (pools to empty, ids that map to it).
    pool_providers: tuple[str, ...] = ()
    # Env vars the old plugin adopted on first use, when LEGACY_ENV_VARS has none.
    legacy_env_vars: tuple[str, ...] = ()
    # The old account plugins deleted any <PREFIX>_API_KEY_* var they removed,
    # even after a rename; provider-keys only deleted the var named after the label.
    env_owned_by_prefix: bool = False
    # The old account plugins emptied the pool on every adoption pass.
    adopt_always_drops_pool: bool = False
    # With auto-switching on, only keys of these kinds are ever switched TO.
    # NanoGPT: a subscription-only key cannot spend a balance, so cycling among
    # them can never silently spend Pay As You Go money.
    auto_only_kinds: tuple[str, ...] | None = None
    # "module:function" hooks, resolved lazily (the modules import this one).
    adopt_hook: str = ""  # (secret) -> (base label, extra row fields)
    meta_hook: str = ""   # (secret) -> extra row fields for a newly added key


POLICIES: dict[str, Policy] = {
    "nanogpt": Policy(
        display="NanoGPT", auto_default=False, pool_providers=("nanogpt",),
        legacy_env_vars=("NANOGPT_API_KEY", "HERMES_CUSTOM_NANOGPT_API_KEY"),
        env_owned_by_prefix=True, adopt_always_drops_pool=True, auto_only_kinds=("subscription",),
        adopt_hook="accounts_nanogpt:adopt_entry", meta_hook="accounts_nanogpt:meta_for_new_key"),
    "opencode": Policy(
        display="OpenCode", auto_default=False, pool_providers=("opencode-zen", "opencode-go"),
        legacy_env_vars=("OPENCODE_ZEN_API_KEY", "OPENCODE_GO_API_KEY"),
        env_owned_by_prefix=True, adopt_always_drops_pool=True),
}
_DEFAULT_POLICY = Policy()


def policy(provider: str) -> Policy:
    return POLICIES.get(section_for(provider), _DEFAULT_POLICY)


def section_for(provider: str) -> str:
    """The store section for a Hermes provider id ("opencode-go" -> "opencode")."""
    clean = (provider or "").strip().lower()
    for name, rules in POLICIES.items():
        if clean in rules.pool_providers:
            return name
    return clean


def pool_providers(provider: str) -> tuple[str, ...]:
    name = section_for(provider)
    return POLICIES.get(name, _DEFAULT_POLICY).pool_providers or (name,)


def _hook(spec: str) -> Callable[..., Any]:
    module_name, _, func = spec.partition(":")
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return getattr(importlib.import_module(module_name), func)


class KeyError_(ValueError):
    """A user-facing problem (bad label, unknown provider or key)."""


@dataclass(frozen=True)
class Key:
    provider: str
    label: str
    env_var: str
    active: bool
    skip: bool = False  # never picked by auto-cycling; only used when made active by hand
    # Extra row fields kept with the key (NanoGPT's "kind"); never key material.
    meta: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def secret(self) -> str:
        return read_secret(self.env_var)

    @property
    def key(self) -> str:
        """The account plugins called the secret ``key``; their callers still do."""
        return self.secret

    @property
    def kind(self) -> str:
        return str(self.meta.get("kind") or "unknown")

    @property
    def masked(self) -> str:
        secret = self.secret
        if not secret:
            return "(key missing from .env)"
        return f"...{secret[-4:]}" if len(secret) > 8 else "..."


def _sync_mirror(provider: str) -> None:
    mirror = ENV_MIRROR.get(provider)
    if not mirror:
        return
    key = active_key(provider)
    if key is None:
        # Last key removed: a leftover copy would keep the provider listed with a dead key.
        if read_secret(mirror):
            _delete_secret(mirror)
    elif key.secret and read_secret(mirror) != key.secret:
        _write_secret(mirror, key.secret)


# ── Hermes seams (late imports: this module loads during provider discovery) ──


def _home() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def read_secret(env_var: str) -> str:
    if not env_var:
        return ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv

        return (get_env_value_prefer_dotenv(env_var) or "").strip()
    except Exception:
        return (os.environ.get(env_var) or "").strip()


def _write_secret(env_var: str, value: str) -> None:
    from hermes_cli.config import save_env_value

    save_env_value(env_var, value)


def _delete_secret(env_var: str) -> None:
    from hermes_cli.config import remove_env_value

    remove_env_value(env_var)


def _drop_pool_rows(provider: str) -> int:
    """Empty the credential pool(s) fed by *provider*'s section.

    Hermes rebuilds a pool from ``seed_pool_credentials`` on next use, so this is
    how a change to the keys or their order reaches it. OpenCode's section feeds
    two pools (Zen and Go).
    """
    removed = 0
    for pool_name in pool_providers(provider):
        try:
            from agent.credential_pool import load_pool

            pool = load_pool(pool_name)
            while pool.entries():
                if pool.remove_index(1) is None:
                    break
                removed += 1
        except Exception:
            continue
    return removed


# ── Store ─────────────────────────────────────────────────────────────────────


def store_path() -> Path:
    return _home() / "plugin-data" / "accounts" / "keys.json"


def _empty() -> dict:
    return {"version": STORE_VERSION, "providers": {}}


def _load() -> dict:
    path = store_path()
    ensure_migrated(path)
    try:
        stat = path.stat()
    except OSError:
        return _empty()
    signature = (stat.st_mtime_ns, stat.st_size)
    with _lock:
        cached = _cache.get(str(path))
        if cached and cached[0] == signature:
            return cached[1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _empty()
        if not isinstance(data, dict) or not isinstance(data.get("providers"), dict):
            return _empty()
        _cache[str(path)] = (signature, data)
        return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    with _lock:
        _cache.pop(str(path), None)


def _save(data: dict) -> None:
    path = store_path()
    if not path.exists() and str(path) not in _migration_checked:
        # The old stores could not be read yet. Writing now would create keys.json without their
        # keys, and the migration would then be skipped for good.
        raise KeyError_("The saved keys from the old plugins could not be read yet (a file may be locked). "
                        "Try again in a moment.")
    _write(path, data)


def _mutable() -> dict:
    return json.loads(json.dumps(_load()))


def _section(data: dict, provider: str) -> dict:
    section = data["providers"].setdefault(provider, {})
    section.setdefault("active", "")
    if not isinstance(section.get("keys"), dict):
        section["keys"] = {}
    return section


def normalize_label(label: str) -> str:
    clean = (label or "").strip().lower()
    if not _LABEL_RE.match(clean):
        raise KeyError_(
            f"'{label}' is not a valid label. Use 1-32 characters: a-z, 0-9, '-' or '_', "
            "starting with a letter or digit."
        )
    return clean


def providers_with_keys() -> list[str]:
    return sorted(p for p, s in _load()["providers"].items() if isinstance(s, dict) and s.get("keys"))


def list_keys(provider: str) -> list[Key]:
    name = section_for(provider)
    section = _load()["providers"].get(name)
    if not isinstance(section, dict) or not isinstance(section.get("keys"), dict):
        return []
    active = section.get("active") or ""
    return [Key(name, label, str(row.get("env") or ""), label == active, bool(row.get("skip")),
                {k: v for k, v in row.items() if k not in ("env", "skip")})
            for label, row in sorted(section["keys"].items()) if isinstance(row, dict)]


# ── Auto-cycling and the free-only model list ─────────────────────────────────


def auto_cycle(provider: str) -> bool:
    """Whether Hermes may move to the provider's next key when one hits its limit.

    Free providers: on unless switched off. NanoGPT and OpenCode: off unless the
    user switched it on for that provider.
    """
    name = section_for(provider)
    section = _load()["providers"].get(name)
    value = section.get("auto") if isinstance(section, dict) else None
    if POLICIES.get(name, _DEFAULT_POLICY).auto_default:
        return value is not False
    return value is True


def set_auto_cycle(provider: str, on: bool) -> None:
    name = section_for(provider)
    data = _mutable()
    _section(data, name)["auto"] = bool(on)
    _save(data)
    _drop_pool_rows(name)


def set_skip(provider: str, label: str, on: bool) -> Key:
    name = section_for(provider)
    key = get_key(name, label)
    data = _mutable()
    row = _section(data, name)["keys"][key.label]
    if on:
        row["skip"] = True
    else:
        row.pop("skip", None)
    _save(data)
    _drop_pool_rows(name)
    return get_key(name, key.label)


def set_meta(provider: str, label: str, **fields: Any) -> Key:
    """Record extra row fields for a key (NanoGPT's billing kind)."""
    name = section_for(provider)
    key = get_key(name, label)
    data = _mutable()
    row = _section(data, name)["keys"][key.label]
    for field_name, value in fields.items():
        if field_name in ("env", "skip"):
            raise KeyError_(f"'{field_name}' is not metadata.")
        row[field_name] = value
    _save(data)
    # The pool is seeded from cycle_order, which reads the NanoGPT kind: rebuild it so a key
    # re-detected as pay-as-you-go can never stay in rotation.
    _drop_pool_rows(name)
    return get_key(name, key.label)


def cycle_order(provider: str) -> list[Key]:
    """Keys Hermes may use for *provider*, in order: the active one, then the rest.

    With auto-cycling off this is just the active key. Keys marked ``skip`` are
    left out unless they are the active one (chosen by hand), and so are keys
    whose kind the provider's policy never switches to.
    """
    name = section_for(provider)
    keys = [k for k in list_keys(name) if k.secret]
    active = [k for k in keys if k.active]
    if not auto_cycle(name):
        return active
    start = keys.index(active[0]) if active else 0
    rotated = keys[start:] + keys[:start]  # carry on from the active key, wrapping round
    only = POLICIES.get(name, _DEFAULT_POLICY).auto_only_kinds
    return [k for k in rotated if k.active or (not k.skip and (only is None or k.kind in only))]


def show_paid() -> bool:
    """False (default): model lists show only what the provider gives for free."""
    return _load().get("show_paid") is True


def set_show_paid(on: bool) -> None:
    data = _mutable()
    data["show_paid"] = bool(on)
    _save(data)


def sync_all() -> None:
    """Make Hermes's own env var for every provider with saved keys hold the active key."""
    for provider in providers_with_keys():
        if provider in ENV_MIRROR:
            adopt_existing_keys(provider)
            _sync_mirror(provider)


def get_key(provider: str, label: str) -> Key:
    name = section_for(provider)
    clean = (label or "").strip().lower()
    for key in list_keys(name):
        if key.label == clean:
            return key
    display = POLICIES.get(name, _DEFAULT_POLICY).display
    if display:
        known = ", ".join(k.label for k in list_keys(name)) or "none yet"
        raise KeyError_(f"No {display} account named '{label}'. Known accounts: {known}.")
    known = ", ".join(k.label for k in list_keys(name)) or "none yet"
    raise KeyError_(f"No {name} key named '{label}'. Saved keys: {known}.")


def active_key(provider: str) -> Key | None:
    for key in list_keys(provider):
        if key.active:
            return key
    return None


def key_for_secret(provider: str, secret: str) -> Key | None:
    if not secret:
        return None
    for key in list_keys(provider):
        if key.secret == secret:
            return key
    return None


def _slug(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", text.upper())


def _env_name(provider: str, label: str) -> str:
    # Same names the three old plugins wrote: NVIDIA_API_KEY_PAID,
    # NANOGPT_API_KEY_SUB, OPENCODE_API_KEY_WORK (the section is "opencode").
    return f"{_slug(provider)}_API_KEY_{_slug(label)}"


def _free_label(taken, base: str) -> str:
    label, n = base, 2
    while label in taken:
        label, n = f"{base}{n}", n + 1
    return label


def adopt_existing_keys(provider: str) -> list[Key]:
    """Take over the keys Hermes already has for *provider*, then empty its pool.

    Each env var Hermes reads for the provider that holds a key becomes a saved
    key pointing at that var (nothing is copied or moved, except out of a mirror
    var, which every switch overwrites).
    """
    name = section_for(provider)
    rules = POLICIES.get(name, _DEFAULT_POLICY)
    adopted: list[Key] = []
    data = _mutable()
    section = _section(data, name)
    known_envs = {str(row.get("env")) for row in section["keys"].values() if isinstance(row, dict)}
    seen = {k.secret for k in list_keys(name) if k.secret}
    for env_var in LEGACY_ENV_VARS.get(name) or rules.legacy_env_vars:
        secret = read_secret(env_var)
        if not secret or env_var in known_envs or secret in seen:
            continue
        base, meta = _hook(rules.adopt_hook)(secret) if rules.adopt_hook else ("main", {})
        label = _free_label(section["keys"], base)
        if env_var == ENV_MIRROR.get(name):
            # The mirror var gets overwritten on every switch: give this key its own var.
            env_var = _env_name(name, label)
            _write_secret(env_var, secret)
        section["keys"][label] = {"env": env_var, **meta}
        seen.add(secret)
        if not section["active"]:
            section["active"] = label
        _save(data)
        adopted.append(get_key(name, label))
    # A pooled key rotates on billing errors: for the paid providers that is the
    # failover their plugins existed to prevent, so their pools are always emptied.
    if adopted or rules.adopt_always_drops_pool:
        _drop_pool_rows(name)  # rebuilt from the saved keys, in cycle order, on next use
    return adopted


def add_key(provider: str, label: str, secret: str, meta: dict | None = None) -> Key:
    """Store *secret* in ``.env`` under a label. A provider's first key becomes active."""
    name = section_for(provider)
    rules = POLICIES.get(name, _DEFAULT_POLICY)
    clean = normalize_label(label)
    secret = (secret or "").strip()
    if not secret:
        raise KeyError_("The API key is empty.")
    adopt_existing_keys(name)
    data = _mutable()
    section = _section(data, name)
    if clean in section["keys"]:
        if rules.display:
            raise KeyError_(f"An account named '{clean}' already exists. Remove it first or pick another label.")
        raise KeyError_(f"{name} already has a key named '{clean}'. Remove it first or pick another label.")
    for key in list_keys(name):
        if key.secret == secret:
            raise KeyError_(f"That key is already saved as '{key.label}'.")
    env_var = _env_name(name, clean)
    if any(isinstance(row, dict) and row.get("env") == env_var for row in section["keys"].values()):
        raise KeyError_(f"'{clean}' is too close to an existing label. Pick a more distinct one.")
    if meta is None and rules.meta_hook:
        meta = _hook(rules.meta_hook)(secret)
    _write_secret(env_var, secret)
    section["keys"][clean] = {"env": env_var, **(meta or {})}
    if not section["active"]:
        section["active"] = clean
    _save(data)
    _sync_mirror(name)
    _drop_pool_rows(name)
    return get_key(name, clean)


def use_key(provider: str, label: str) -> Key:
    name = section_for(provider)
    key = get_key(name, label)
    if not key.secret:
        if POLICIES.get(name, _DEFAULT_POLICY).display:
            raise KeyError_(f"Account '{key.label}' has no key: {key.env_var} is missing from .env.")
        raise KeyError_(f"Key '{key.label}' is empty: {key.env_var} is missing from .env.")
    data = _mutable()
    _section(data, name)["active"] = key.label
    _save(data)
    _sync_mirror(name)
    _drop_pool_rows(name)  # restart the cycle from the key just chosen
    return get_key(name, key.label)


def rename_key(provider: str, old: str, new: str) -> Key:
    name = section_for(provider)
    key = get_key(name, old)
    clean = normalize_label(new)
    data = _mutable()
    section = _section(data, name)
    if clean in section["keys"]:
        if POLICIES.get(name, _DEFAULT_POLICY).display:
            raise KeyError_(f"An account named '{clean}' already exists.")
        raise KeyError_(f"{name} already has a key named '{clean}'.")
    section["keys"][clean] = section["keys"].pop(key.label)
    if section["active"] == key.label:
        section["active"] = clean
    _save(data)
    _drop_pool_rows(name)
    return get_key(name, clean)


def remove_key(provider: str, label: str) -> Key:
    """Forget a key and delete its secret from ``.env`` when this plugin wrote it.

    Env vars Hermes itself reads (``NVIDIA_API_KEY``, ``NANOGPT_API_KEY``,
    ``OPENCODE_ZEN_API_KEY``...) are never deleted: other code reads them. A
    mirror var follows the active key and is cleared when the last key goes.
    """
    name = section_for(provider)
    key = get_key(name, label)
    data = _mutable()
    section = _section(data, name)
    section["keys"].pop(key.label, None)
    if section["active"] == key.label:
        section["active"] = next(iter(sorted(section["keys"])), "")
    _save(data)
    if POLICIES.get(name, _DEFAULT_POLICY).env_owned_by_prefix:
        owned = key.env_var.startswith(f"{_slug(name)}_API_KEY_")
    else:
        owned = key.env_var == _env_name(name, key.label)
    if owned:
        _delete_secret(key.env_var)
    _sync_mirror(name)
    _drop_pool_rows(name)
    return key


# ── One-time migration from the three stores this one replaced ────────────────

# (old plugin, file under plugin-data/, section it becomes; None = keep its sections)
OLD_STORES: tuple[tuple[str, str, str | None], ...] = (
    ("provider-keys", "provider-keys/keys.json", None),
    ("nanogpt-accounts", "nanogpt-accounts/accounts.json", "nanogpt"),
    ("opencode-accounts", "opencode-accounts/accounts.json", "opencode"),
)


class _StoreUnreadable(OSError):
    """An old store exists but cannot be read right now (locked, scanned): try again later."""


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        # Treating a briefly locked store as absent would drop its keys from the migration for good.
        raise _StoreUnreadable(f"{path}: {exc}") from exc
    try:
        return json.loads(text)
    except ValueError:
        return None  # corrupt: skipped, as before


def _clean_section(active: Any, keys: Any, auto: Any = None) -> dict:
    """A section with only well-formed rows; every field of a row is kept as it was."""
    rows = {str(label): dict(row) for label, row in (keys or {}).items()
            if isinstance(row, dict) and isinstance(row.get("env"), str) and row.get("env")}
    section = {"active": active if isinstance(active, str) else "", "keys": rows}
    if isinstance(auto, bool):
        section["auto"] = auto
    return section


def migrated_store(data_dir: Path) -> dict | None:
    """The new store built from the old ones under *data_dir*, or None when none exists.

    * ``provider-keys/keys.json`` ``{"providers": {p: {active, auto?, keys}}, "show_paid"?}``:
      sections are kept as they are (labels, active, auto, skip, env names).
    * ``nanogpt-accounts/accounts.json`` and ``opencode-accounts/accounts.json``
      ``{"active": label, "accounts": {label: {"env", "kind"?}}}``: become the
      ``nanogpt`` and ``opencode`` sections. They had no auto flag, so the
      manual default applies.
    """
    found: list[str] = []
    providers: dict[str, dict] = {}
    show_paid = False
    for source, relative, section_name in OLD_STORES:
        old = _read_json(data_dir / relative)
        if not isinstance(old, dict):
            continue
        if section_name is None:
            if not isinstance(old.get("providers"), dict):
                continue
            found.append(source)
            for name, section in old["providers"].items():
                if isinstance(section, dict):
                    providers[str(name)] = _clean_section(section.get("active"), section.get("keys")
                                                          if isinstance(section.get("keys"), dict) else {},
                                                          section.get("auto"))
            show_paid = old.get("show_paid") is True
        else:
            if not isinstance(old.get("accounts"), dict):
                continue
            found.append(source)
            # The account plugin was the only writer for its provider: it wins.
            providers[section_name] = _clean_section(old.get("active"), old["accounts"])
    if not found:
        return None
    data = {"version": STORE_VERSION, "providers": providers, "migrated_from": found}
    if show_paid:
        data["show_paid"] = True
    return data


def ensure_migrated(path: Path | None = None) -> bool:
    """Build ``keys.json`` from the old stores once, if it does not exist yet.

    Idempotent: an existing ``keys.json`` is never touched, and neither are the
    old files. True when this call wrote the new store.
    """
    path = path or store_path()
    marker = str(path)
    if marker in _migration_checked:
        return False
    with _lock:
        if marker in _migration_checked:
            return False
        try:
            if path.exists():
                _migration_checked.add(marker)
                return False
            data = migrated_store(path.parent.parent)
            if data is None:
                _migration_checked.add(marker)
                return False
            _write(path, data)
        except OSError as exc:  # a locked plugin-data folder must not stop the providers loading
            # Not marked as checked: the next load tries again rather than starting from an empty store.
            logger.warning("accounts: could not migrate the old key stores yet (%s); will retry", exc)
            return False
        _migration_checked.add(marker)
        logger.info("accounts: built %s from %s (the old files are kept)", path, ", ".join(data["migrated_from"]))
        return True
