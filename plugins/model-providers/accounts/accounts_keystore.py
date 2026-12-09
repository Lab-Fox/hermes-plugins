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

import hashlib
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
# free-tier providers use this. NanoGPT and OpenCode resolve the active key
# themselves and reach the model pickers through their credential pool, which
# always holds the active key (accounts/__init__.py, seed_pool_credentials).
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
    if key is None or not key.secret:
        # No key to start with: a leftover copy would keep the provider listed with a
        # dead or removed key. (Its value was taken in as a saved key before this runs.)
        if read_secret(mirror):
            _delete_secret(mirror)
    elif read_secret(mirror) != key.secret:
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


def _in_dotenv(env_var: str) -> str:
    """The value ``.env`` itself holds for *env_var* (no fallback to the process environment)."""
    try:
        from hermes_cli.config import load_env

        return str(load_env().get(env_var) or "")
    except Exception:
        return ""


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


def _drop_foreign_rows(provider: str) -> int:
    """Remove pool rows that Accounts does not seed (added on Hermes's credentials page, say).

    Rows Accounts seeds keep their state, so a key Hermes is resting after a limit
    stays resting when another Hermes process starts.
    """
    wanted = {f"env:{key.env_var}" for key in cycle_order(provider)}
    removed = 0
    for pool_name in pool_providers(provider):
        try:
            from agent.credential_pool import load_pool

            pool = load_pool(pool_name)
            index = 1
            for entry in list(pool.entries()):
                if entry.source in wanted or pool.remove_index(index) is None:
                    index += 1
                else:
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
    keys = [k for k in list_keys(name) if k.secret and not _withdrawn(name, k)]
    active = [k for k in keys if k.active]
    if not active and not POLICIES.get(name, _DEFAULT_POLICY).auto_default:
        return []  # paid and no key chosen: requests stop until the user picks one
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
    """Runs at every plugin load, for every provider with saved keys:

    1. rows still pointing at a var Hermes's own settings can delete get their own var;
    2. a key newly typed into Hermes's provider settings is taken in (adopt_existing_keys),
       and a paid key that was only ever taken in from there, and was deleted there since,
       is let go (_withdraw_deleted);
    3. an active key whose secret is gone falls back to one the provider's policy allows;
    4. free-tier providers get their own env var set to the active key (the mirror).

    For the paid providers, pool rows Accounts did not put there (Hermes's
    credentials page) are removed, so Hermes cannot rotate onto a key that spends
    money; the rows Accounts seeds keep their rate-limit state.
    """
    for provider in providers_with_keys():
        try:
            _repoint_hermes_vars(provider)
            adopt_existing_keys(provider, at_start=True)
            _repair_active(provider)
            _sync_mirror(provider)
        except KeyError_:
            continue  # one provider's store problem must not stop the others


def _hermes_vars(name: str) -> set[str]:
    """Env vars Hermes itself reads (or its settings write) for section *name*."""
    rules = POLICIES.get(name, _DEFAULT_POLICY)
    found = set(LEGACY_ENV_VARS.get(name) or ()) | set(rules.legacy_env_vars)
    if ENV_MIRROR.get(name):
        found.add(ENV_MIRROR[name])
    return found


def _own_env(section: dict, name: str, label: str) -> str:
    """A var for *label* that no saved row uses yet."""
    used = {str(row.get("env")) for row in section["keys"].values() if isinstance(row, dict)}
    env_var, n = _env_name(name, label), 2
    while env_var in used:
        env_var, n = _env_name(name, f"{label}_{n}"), n + 1
    return env_var


def _repoint_hermes_vars(provider: str) -> int:
    """Give rows that point at a Hermes var (adopted before 2.0.1) a var of their own.

    Hermes's provider settings delete their var when the user removes a key there;
    a saved key pointing at it would lose its secret. The secret is copied, the
    Hermes var keeps its value.
    """
    name = section_for(provider)
    hermes = _hermes_vars(name)
    data = _mutable()
    section = _section(data, name)
    moved = 0
    for label, row in section["keys"].items():
        if not isinstance(row, dict) or str(row.get("env")) not in hermes:
            continue
        secret = read_secret(str(row["env"]))
        if not secret:
            continue  # already gone: _repair_active deals with an empty active key
        env_var = _own_env(section, name, label)
        _write_secret(env_var, secret)
        row["from"] = row["env"]
        row["env"] = env_var
        row["own"] = True
        moved += 1
    if moved:
        _save(data)
        _drop_pool_rows(name)
    return moved


def _fallback_label(name: str) -> str:
    """The key to start with when the active one is gone, or "" to leave the choice to the user.

    Free tiers: the first saved key with a secret, keys not left out of
    auto-switching first. NanoGPT: only a subscription-only key that is not left
    out (a key that could spend the balance is never chosen by itself). Other paid
    providers (OpenCode): only a sole remaining key, as a first key is.
    """
    rules = POLICIES.get(name, _DEFAULT_POLICY)
    usable = [k for k in list_keys(name) if k.secret and not _withdrawn(name, k)]
    if rules.auto_default:
        pick = next((k for k in usable if not k.skip), None) or (usable[0] if usable else None)
    elif rules.auto_only_kinds is not None:
        pick = next((k for k in usable if not k.skip and k.kind in rules.auto_only_kinds), None)
    else:
        pick = usable[0] if len(usable) == 1 else None
    return pick.label if pick else ""


def _repair_active(provider: str) -> Key | None:
    """When the active key's secret is gone, start with another key the policy allows (_fallback_label)."""
    name = section_for(provider)
    current = active_key(name)
    if current is not None and current.secret and not _withdrawn(name, current):
        return None
    choice = _fallback_label(name)
    if not choice or (current is not None and choice == current.label):
        return None
    data = _mutable()
    _section(data, name)["active"] = choice
    _save(data)
    _drop_pool_rows(name)
    return get_key(name, choice)


# ── Keys deleted elsewhere ────────────────────────────────────────────────────


def _fingerprint(secret: str) -> str:
    """A one-way tag for a removed secret, so it is not taken in again. Not key material."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:24]


_MAX_DISMISSED = 100


def _is_suppressed(name: str, env_var: str) -> bool:
    try:
        from hermes_cli.auth import is_source_suppressed
    except Exception:
        return False
    for pool_name in pool_providers(name):
        try:
            if is_source_suppressed(pool_name, f"env:{env_var}"):
                return True
        except Exception:
            continue
    return False


def _withdrawn(name: str, key: Key) -> bool:
    """A paid key that was only ever taken in from a Hermes var, which the user then
    deleted in Hermes's provider settings (the var is gone and Hermes suppressed it).

    Paid providers only: deleting a NanoGPT or OpenCode key in Hermes must stop it
    spending, as it did before Accounts kept copies. Keys added in Accounts have no
    ``from`` and are never withdrawn.
    """
    source = key.meta.get("from")
    if not source or POLICIES.get(name, _DEFAULT_POLICY).auto_default:
        return False
    if read_secret(str(source)):
        return False
    if _held_elsewhere(name, key):
        return False  # e.g. OpenCode's Zen entry deleted while its Go entry keeps the same key
    return _is_suppressed(name, str(source))


def _held_elsewhere(name: str, key: Key) -> str:
    """Another Hermes var for *name* that still holds *key*'s secret, or ""."""
    secret = key.secret
    if not secret:
        return ""
    return next((v for v in sorted(_hermes_vars(name)) if v != key.meta.get("from") and read_secret(v) == secret), "")


NO_ACTIVE_KEY = ("", "accounts: no key chosen")


def usable_active(provider: str) -> Key | None:
    """The active key when requests may go out on it: it has a secret and was not withdrawn."""
    key = active_key(provider)
    if key is None or not key.secret or _withdrawn(section_for(provider), key):
        return None
    return key


def _withdraw_deleted(name: str) -> list[str]:
    """Let go of withdrawn keys (see _withdrawn): forget them and delete their copies.

    A key whose Hermes var was emptied while another Hermes var still holds it
    keeps its label, kind and place: its ``from`` moves to that var.
    """
    moves = {}
    for key in list_keys(name):
        source = key.meta.get("from")
        if source and not read_secret(str(source)):
            other = _held_elsewhere(name, key)
            if other:
                moves[key.label] = other
    if moves:
        data = _mutable()
        for label, other in moves.items():
            _section(data, name)["keys"][label]["from"] = other
        _save(data)
    gone = [k for k in list_keys(name) if _withdrawn(name, k)]
    if not gone:
        return []
    data = _mutable()
    section = _section(data, name)
    for key in gone:
        section["keys"].pop(key.label, None)
        if key.meta.get("own"):
            _delete_secret(key.env_var)
    if section["active"] not in section["keys"]:
        section["active"] = ""
    _save(data)
    if not section["active"]:
        label = _fallback_label(name)
        if label:
            data = _mutable()
            _section(data, name)["active"] = label
            _save(data)
    _drop_pool_rows(name)
    return [k.label for k in gone]


def _unsuppress(name: str, env_var: str) -> None:
    """Undo a Hermes suppression of this plugin's own var, so the pool seeds it again.

    Hermes suppresses a pool source when the user removes it (``hermes auth remove``
    or a delete in provider settings); a key the user then adds or picks here again
    must count.
    """
    try:
        from hermes_cli.auth import unsuppress_credential_source
    except Exception:
        return
    for pool_name in pool_providers(name):
        try:
            unsuppress_credential_source(pool_name, f"env:{env_var}")
        except Exception:
            continue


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


def adopt_existing_keys(provider: str, at_start: bool = False) -> list[Key]:
    """Take over the keys Hermes already has for *provider*, then empty its pool.

    Each env var Hermes reads for the provider that holds a key it does not know
    yet becomes a saved key. The secret is copied into a var of its own: Hermes's
    provider settings delete their var when a key is removed there, and a mirror
    var is overwritten on every switch. The Hermes var keeps its value.

    A new key found in a free-tier provider's mirror var was typed into Hermes's
    provider settings after Accounts set it: it becomes the active key, as the
    user's latest choice. Paid providers (NanoGPT, OpenCode) never switch keys by
    themselves: a new key there is saved but only made active if none is.
    Adoption never contacts a provider (NanoGPT's billing kind is left to detect).
    A key the user removed in Accounts is not taken in again (its fingerprint is
    kept in the section's ``dismissed`` list), and a paid key deleted in Hermes's
    settings since it was taken in is let go first.

    *at_start* (sync_all, run by every Hermes process): a paid pool is not emptied
    unless something changed; only rows Accounts did not put there are removed.
    """
    name = section_for(provider)
    rules = POLICIES.get(name, _DEFAULT_POLICY)
    withdrawn = _withdraw_deleted(name)
    adopted: list[Key] = []
    data = _mutable()
    section = _section(data, name)
    known_envs = {str(row.get("env")) for row in section["keys"].values() if isinstance(row, dict)}
    seen = {k.secret for k in list_keys(name) if k.secret}
    dismissed = set(section.get("dismissed") or ())
    for env_var in LEGACY_ENV_VARS.get(name) or rules.legacy_env_vars:
        secret = read_secret(env_var)
        if not secret or env_var in known_envs or secret in seen:
            continue
        if _fingerprint(secret) in dismissed:
            if env_var != ENV_MIRROR.get(name) or _in_dotenv(env_var) != secret:
                continue  # a leftover copy of a key removed in Accounts (or a Windows/shell variable)
            # Accounts rewrote the mirror in .env when the key was removed: finding it in .env
            # again means it was typed into Hermes's settings again, on purpose.
            section["dismissed"] = [f for f in section["dismissed"] if f != _fingerprint(secret)]
        base, meta = _hook(rules.adopt_hook)(secret) if rules.adopt_hook else ("main", {})
        label = _free_label(section["keys"], base)
        from_mirror = env_var == ENV_MIRROR.get(name)
        own = _own_env(section, name, label)
        _write_secret(own, secret)
        section["keys"][label] = {"env": own, "own": True, "from": env_var, **meta}
        seen.add(secret)
        if not section["active"] or (from_mirror and rules.auto_default):
            section["active"] = label
        _save(data)
        adopted.append(get_key(name, label))
    # A pooled key rotates on billing errors: for the paid providers that is the
    # failover their plugins existed to prevent, so their pools are always emptied.
    if adopted or (rules.adopt_always_drops_pool and not withdrawn and not at_start):
        _drop_pool_rows(name)  # rebuilt from the saved keys, in cycle order, on next use
    elif rules.adopt_always_drops_pool and at_start and not withdrawn:
        _drop_foreign_rows(name)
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
    section["keys"][clean] = {"env": env_var, "own": True, **(meta or {})}
    if section.get("dismissed"):
        section["dismissed"] = [f for f in section["dismissed"] if f != _fingerprint(secret)]
    if not section["active"]:
        section["active"] = clean
    _save(data)
    _unsuppress(name, env_var)
    _sync_mirror(name)
    _drop_pool_rows(name)
    return get_key(name, clean)


def use_key(provider: str, label: str) -> Key:
    name = section_for(provider)
    adopt_existing_keys(name)  # a key typed into Hermes's settings is saved before the mirror is rewritten
    key = get_key(name, label)
    if not key.secret:
        if POLICIES.get(name, _DEFAULT_POLICY).display:
            raise KeyError_(f"Account '{key.label}' has no key: {key.env_var} is missing from .env.")
        raise KeyError_(f"Key '{key.label}' is empty: {key.env_var} is missing from .env.")
    data = _mutable()
    _section(data, name)["active"] = key.label
    _save(data)
    _unsuppress(name, key.env_var)
    _sync_mirror(name)
    _drop_pool_rows(name)  # restart the cycle from the key just chosen
    return get_key(name, key.label)


def rename_key(provider: str, old: str, new: str) -> Key:
    name = section_for(provider)
    adopt_existing_keys(name)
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
    mirror var follows the active key and is cleared when no key is left to start with.

    The removed secret's fingerprint is kept, so a copy still in a Hermes var is
    not taken in again. When the active key goes, the next one follows the
    provider's policy (_fallback_label): NanoGPT never moves onto a key that can
    spend the balance, and OpenCode with several accounts left waits for a pick.
    """
    name = section_for(provider)
    adopt_existing_keys(name)  # save a key typed into Hermes's settings before the mirror changes
    key = get_key(name, label)
    secret = key.secret
    data = _mutable()
    section = _section(data, name)
    row = section["keys"].pop(key.label, None) or {}
    if secret:
        tags = [f for f in (section.get("dismissed") or []) if f != _fingerprint(secret)]
        section["dismissed"] = (tags + [_fingerprint(secret)])[-_MAX_DISMISSED:]
    was_active = section["active"] == key.label
    if was_active:
        section["active"] = ""
    _save(data)
    if was_active:
        successor = _fallback_label(name)
        if successor:
            data = _mutable()
            _section(data, name)["active"] = successor
            _save(data)
    # A var this plugin wrote ("own", kept through renames), or one named after the
    # label; the account plugins owned every <SECTION>_API_KEY_* var. A var made by
    # hand for the old provider-keys store is left alone, and Hermes's own never go.
    owned = (bool(row.get("own")) or key.env_var == _env_name(name, key.label)
             or (POLICIES.get(name, _DEFAULT_POLICY).env_owned_by_prefix
                 and key.env_var.startswith(f"{_slug(name)}_API_KEY_")))
    owned = owned and key.env_var not in _hermes_vars(name)
    if owned and any(isinstance(row, dict) and row.get("env") == key.env_var for row in section["keys"].values()):
        owned = False  # another saved key still uses it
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
