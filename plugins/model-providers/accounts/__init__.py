"""Accounts: every provider whose API keys the accounts plugin switches.

This is the model-provider half of the ``accounts`` plugin. Hermes loads
model providers with its own loader from ``plugins/model-providers/<name>/``
before general plugins, so the key store and the profiles live here and the
commands, Desktop menu and image backend live in ``plugins/accounts``.

It replaces three provider plugins and keeps what each registered:

* **Free-tier providers** (old ``free-providers``), driven by
  ``accounts_catalog.py``. Providers Hermes does not ship (ModelScope, LLM7,
  OrcaRouter, ...) are registered as plain OpenAI-compatible API-key
  providers. Providers Hermes already ships (NVIDIA, OpenRouter, ...) are
  re-registered as a subclass of their own profile class that only changes the
  key lookup, so their headers, reasoning controls and catalogs stay Hermes's.
  Hermes's credential pool moves to the next key when one is limited (see
  ``accounts_limits.py`` for why that needed help).
* **NanoGPT** (old ``nanogpt``): the profile resolves the active key itself and
  keeps the credential pool empty, so Hermes never rotates from a subscription
  key to a Pay As You Go key on its own.
* **OpenCode** (old ``opencode-accounts``): the built-in ``opencode-zen`` and
  ``opencode-go`` profiles re-registered so both use the one active account,
  plus ``opencode-free`` (Zen's free models through ``opencode_free.py``; see
  ``README.md`` for the compatibility notice).

Provider ids, display names, env var names and model ids are unchanged, so a
config.yaml naming any of them keeps working. Each block is registered on its
own: the old plugins were separate, and one failing must not take the others
down. A provider with no saved keys behaves exactly as Hermes ships it.
"""

from __future__ import annotations

import copy
import importlib.util
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PLUGIN_DIR = Path(__file__).parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

# Hermes imports plugin dirs without a package name, so siblings are imported
# from the path. Every name carries an ``accounts_`` prefix: a process that
# still holds the old plugins' ``provider_keys`` / ``nanogpt_accounts`` modules
# in sys.modules must not hand them to this plugin.
import accounts_catalog as catalog  # noqa: E402
import accounts_keystore as keys  # noqa: E402
import accounts_limits as limits  # noqa: E402
import accounts_models as models_cfg  # noqa: E402
import accounts_nanogpt as nanogpt_accounts  # noqa: E402
import accounts_opencode as opencode_accounts  # noqa: E402
import providers  # noqa: E402
from providers import register_provider  # noqa: E402
from providers.base import ProviderProfile  # noqa: E402

logger = logging.getLogger(__name__)
_BUNDLED_DIR = Path(providers.__file__).resolve().parent.parent / "plugins" / "model-providers"

try:
    # Before any profile reads a key: the old stores become keys.json once.
    keys.ensure_migrated()
except Exception as exc:  # noqa: BLE001 -- the providers still load on an empty store
    logger.warning("accounts: key store migration skipped (%s)", exc)


# ── Shared pieces ─────────────────────────────────────────────────────────────


def _pool_rows(section: str, suppressed_sources) -> list[dict]:
    """Credential-pool rows for *section*: the saved keys in cycle order.

    Hermes's own pool does the cycling: it uses the first row and moves to the
    next when one is rate-limited or out of quota. With cycling off this is
    just the active key.
    """
    return [{"source": f"env:{key.env_var}", "access_token": key.secret, "base_url": None, "label": key.label}
            for key in keys.cycle_order(section) if f"env:{key.env_var}" not in suppressed_sources]


def _spent_key_classifier(profile: Any, inner: Any, section: str | None = None):
    """A ``classify_api_error`` hook: a key that is out of allowance is left at once."""
    name = section or profile.name

    def classify(error, *, status_code=None, error_code="", message="", body=None, model=None, **_ignored):
        if callable(inner):
            verdict = inner(error, status_code=status_code, error_code=error_code, message=message,
                            body=body, model=model)
            if verdict is not None:
                return verdict
        if len(keys.cycle_order(name)) < 2:
            return None  # one key, or cycling switched off: nothing to move to, keep Hermes's handling
        if not limits.key_is_spent(status_code, error_code, message, limits.retry_after_seconds(error)):
            return None
        return {"reason": "billing", "should_rotate_credential": True}

    return classify


# ── Free-tier providers (was: free-providers) ─────────────────────────────────


def _free_auth_handler(action: str, args: Any) -> bool:
    """``hermes auth add|status <provider>`` go to the key store, never the pool."""
    provider = str(getattr(args, "provider", "") or "").strip().lower()
    profile = providers.get_provider_profile(provider) if provider else None
    provider = profile.name if profile is not None else provider
    if not provider:
        return False
    if action == "add":
        import getpass

        label = getattr(args, "label", None) or input(f"Label for this {provider} key (e.g. free, paid): ")
        secret = getattr(args, "api_key", None) or getpass.getpass(f"{provider} API key (hidden): ")
        try:
            key = keys.add_key(provider, label, secret)
        except keys.KeyError_ as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Saved {provider} key '{key.label}'. Switch to it with: hermes keys use {provider} {key.label}")
        return True
    if action == "status" and keys.list_keys(provider):
        for key in keys.list_keys(provider):
            print(f"  {'*' if key.active else ' '} {key.label:<14} {key.masked}")
        return True
    return False


class _SwitchableKeys:
    """Mixed in ahead of a free-tier provider profile class."""

    def resolve_api_key_secret(self) -> tuple[str, str] | None:
        key = keys.active_key(self.name)
        if key is None or not key.secret:
            return super().resolve_api_key_secret()
        return key.secret, key.env_var

    def seed_pool_credentials(self, *, suppressed_sources, explicitly_configured):
        if not keys.list_keys(self.name):
            return super().seed_pool_credentials(
                suppressed_sources=suppressed_sources, explicitly_configured=explicitly_configured)
        return _pool_rows(self.name, suppressed_sources)


def _free_only_catalog(profile: Any, rule: str, inner: Any):
    """A ``picker_catalog`` hook listing only the ids matching *rule* while paid models are hidden."""
    pattern = re.compile(rule, re.IGNORECASE)

    def free_catalog(force_refresh: bool = False):
        if inner is not None:
            models = inner(force_refresh)
        else:
            key = keys.active_key(profile.name)
            models = profile.fetch_models(api_key=key.secret if key else None) if key else None
        if not models or keys.show_paid():
            return models
        free = [m for m in models if pattern.search(str(m))]
        return free or models  # a rule that matches nothing is out of date: show the catalog

    return free_catalog


def _switchable(profile: Any) -> Any:
    cls = type(f"Switchable{type(profile).__name__}", (_SwitchableKeys, type(profile)), {})
    clone = copy.copy(profile)
    object.__setattr__(clone, "__class__", cls)
    object.__setattr__(clone, "classify_api_error",
                       _spent_key_classifier(clone, getattr(clone, "classify_api_error", None)))
    if getattr(clone, "auth_handler", None) is None:
        object.__setattr__(clone, "auth_handler", _free_auth_handler)
    rule = catalog.FREE_MODEL_RULES.get(clone.name)
    if rule:
        object.__setattr__(clone, "picker_catalog",
                           _free_only_catalog(clone, rule, getattr(clone, "picker_catalog", None)))
    return clone


def _key_env_vars(profile: Any) -> tuple[str, ...]:
    return tuple(v for v in (getattr(profile, "env_vars", ()) or ()) if not v.endswith("_BASE_URL"))


# Built-in providers whose folder is not named after the provider id.
_BUNDLED_DIRS = {"gemini": "google"}


def _builtin_module(name: str) -> Any | None:
    """The plugin module Hermes ships for provider dir *name*, loaded from the Hermes tree.

    Its own ``register_provider`` calls run too; the caller registers the
    replacement right after, and the last registration wins.
    """
    init = _BUNDLED_DIR / _BUNDLED_DIRS.get(name, name) / "__init__.py"
    if not init.exists():
        return None
    spec = importlib.util.spec_from_file_location(
        f"_accounts_builtin_{name.replace('-', '_')}", init, submodule_search_locations=[str(init.parent)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _builtin_profile(name: str) -> Any | None:
    module = _builtin_module(name)
    if module is None:
        return None
    for value in vars(module).values():
        if isinstance(value, ProviderProfile) and value.name == name:
            return value
    return None


# Providers Hermes now installs as plugins of their own (Gemini: ``plugins/google``). Hermes
# loads those after this one, so their registration is wrapped as it happens; until then the
# key store reads the env vars that plugin declares.
_LATE_WRAP = {"gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY")}
_late_pending: set[str] = set()


def _late_register(profile: Any) -> Any:
    name = getattr(profile, "name", "")
    if name in _late_pending and getattr(profile, "auth_type", "") == "api_key" and not isinstance(profile, _SwitchableKeys):
        try:
            found = _key_env_vars(profile)
            if found:
                keys.LEGACY_ENV_VARS[name] = found
                keys.ENV_MIRROR[name] = found[0]
            profile = _switchable(profile)
        except Exception as exc:  # noqa: BLE001 -- the plugin's own profile still registers
            logger.warning("accounts: %s keeps its own behaviour (%s)", name, exc)
    return _late_register.original(profile)


def _wrap_when_registered(name: str) -> bool:
    if name not in _LATE_WRAP:
        return False
    keys.LEGACY_ENV_VARS.setdefault(name, _LATE_WRAP[name])
    keys.ENV_MIRROR.setdefault(name, _LATE_WRAP[name][0])
    _late_pending.add(name)
    current = providers.register_provider
    if getattr(current, "_accounts_late", False):
        return True
    _late_register.original = getattr(current, "original", current)
    _late_register._accounts_late = True
    providers.register_provider = _late_register
    return True


def _wrap_builtin(name: str) -> bool:
    """Make the key lookup of the built-in provider *name* switchable. False if it cannot be."""
    profile = _builtin_profile(name)
    if profile is None:
        # Moved out of Hermes into its own plugin: wrap it when that plugin registers it.
        return _wrap_when_registered(name)
    if profile.auth_type != "api_key":
        return False
    keys.LEGACY_ENV_VARS[name] = _key_env_vars(profile)
    if keys.LEGACY_ENV_VARS[name]:
        keys.ENV_MIRROR[name] = keys.LEGACY_ENV_VARS[name][0]
    register_provider(_switchable(profile))
    return True


def _register_wrapped() -> None:
    for name in catalog.WRAPPED:
        try:
            if not _wrap_builtin(name):
                # Saved keys for it would never be used: say so instead of failing quietly.
                logger.warning("accounts: built-in %s could not be wrapped; its saved keys are not used", name)
        except Exception as exc:  # noqa: BLE001 -- never take a built-in provider down with us
            logger.warning("accounts: %s keeps its built-in behaviour (%s)", name, exc)


def _register_added() -> None:
    for entry in catalog.ADDED:
        if (_BUNDLED_DIR / entry.name).is_dir():
            # Hermes ships its own now: switch keys on its profile rather than shadowing it,
            # so keys saved for it keep working.
            try:
                if _wrap_builtin(entry.name):
                    continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("accounts: built-in %s could not be wrapped (%s)", entry.name, exc)
            continue
        env_var = catalog.env_var_for(entry.name)
        keys.LEGACY_ENV_VARS[entry.name] = (env_var,)
        keys.ENV_MIRROR[entry.name] = env_var
        register_provider(_switchable(ProviderProfile(
            name=entry.name, aliases=entry.aliases, display_name=entry.display_name,
            description=f"{entry.display_name}: {entry.free}", signup_url=entry.signup_url,
            env_vars=(env_var,), base_url=entry.base_url, auth_type="api_key")))


# ── NanoGPT (was: model-providers/nanogpt) ────────────────────────────────────
#
# NanoGPT (https://nano-gpt.com) resells models from many vendors behind one
# OpenAI-compatible endpoint. Model ids keep their vendor prefix
# (``anthropic/claude-sonnet-5.5``) and reasoning variants use a ``:thinking``
# suffix, so ids are passed through verbatim. API-key traffic must use the
# direct API host ``https://api.nano-gpt.com``: it allows larger request bodies
# and longer runtimes than the website host.


def _nanogpt_auth_handler(action: str, args: Any) -> bool:
    """``hermes auth add|status nanogpt`` go to the account store, never the pool."""
    accounts = nanogpt_accounts
    if action == "add":
        import getpass

        label = getattr(args, "label", None) or input("Label for this key (e.g. sub, paygo): ")
        key = getattr(args, "api_key", None) or getpass.getpass("NanoGPT API key: ")
        try:
            accounts.adopt_existing_keys()
            account = accounts.add_account(label, key)
        except accounts.AccountError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Saved NanoGPT account '{account.label}' ({account.kind}). "
              f"Switch to it with: hermes nanogpt use {account.label}")
        return True
    if action == "status":
        rows = accounts.list_accounts()
        if not rows:
            print("nanogpt: no accounts. Add one with: hermes nanogpt add <label>")
        for row in rows:
            print(f"  {'*' if row.active else ' '} {row.label:<12} {row.kind:<12} {row.masked}")
        return True
    return False


def _percent(window: Any) -> float | None:
    if not isinstance(window, dict):
        return None
    used, remaining = window.get("used"), window.get("remaining")
    # Derived from the raw counts: the docs do not say whether percentUsed is 0-1 or 0-100.
    if isinstance(used, (int, float)) and isinstance(remaining, (int, float)) and used + remaining > 0:
        return 100.0 * used / (used + remaining)
    return None


def _reset_at(window: Any) -> datetime | None:
    raw = window.get("resetAt") if isinstance(window, dict) else None
    if not isinstance(raw, (int, float)) or raw <= 0:
        return None
    return datetime.fromtimestamp(raw / 1000, tz=timezone.utc)


class NanoGPTProfile(ProviderProfile):
    def resolve_api_key_secret(self) -> tuple[str, str] | None:
        # usable_active: a key deleted in Hermes's settings since Accounts took it in is not used.
        account = keys.usable_active(nanogpt_accounts.PROVIDER)
        if account is None:
            # Saved accounts but none chosen: stop here. Hermes's own NANOGPT_API_KEY may hold
            # a key the user removed, or one the no-spend rule refused to pick.
            return keys.NO_ACTIVE_KEY if nanogpt_accounts.list_accounts() else None
        return account.key, account.env_var

    def seed_pool_credentials(self, *, suppressed_sources, explicitly_configured) -> list[dict]:
        # Hermes's model pickers list a provider only when its own env var holds a
        # key or its pool has a row; they never ask resolve_api_key_secret. So the
        # pool always gets the active key, or NanoGPT would be missing from every
        # picker with keys saved only in Accounts. With auto-switching off,
        # cycle_order is just the active key: one row, nothing to rotate to. With
        # it on, the pool holds the active key and subscription-only keys only
        # (see POLICIES), so a rotation can never land on a key that spends the
        # balance.
        return _pool_rows(nanogpt_accounts.PROVIDER, suppressed_sources)

    # ── Per-model limits and settings, from NanoGPT's own catalog (accounts_models) ──

    def get_model_context_length(self, model: str) -> int | None:
        # NanoGPT's window for the model. Hermes's family table only guesses from the
        # name: 1M for minimax-m3 (NanoGPT caps it at 512K), 128K for DeepSeek V4.1
        # Flash (1M here), 256K for community fine-tunes. A custom window from Model
        # settings is a model_overrides entry, which Hermes reads before this.
        row = models_cfg.nanogpt_model(model)
        return row.get("context") if row else None

    def get_max_tokens(self, model: str | None) -> int | None:
        # Every request carries an output budget (some routes refuse one without it):
        # Model settings' custom value, else the model's own ceiling, capped (see
        # accounts_models.AUTO_OUTPUT_CAP for why it is never the full ceiling).
        return models_cfg.max_output(self.name, model or "")

    def implicit_max_output_tokens(self, *, model: str | None = None, base_url: str = "") -> int | None:
        # What compaction keeps free for the answer: the budget the request will carry.
        return models_cfg.max_output(self.name, model) if model else None

    def supported_reasoning_efforts(self, model: str | None) -> tuple[str, ...] | None:
        row = models_cfg.nanogpt_model(model or "")
        return tuple(row.get("reasoning_efforts") or ()) or None if row else None

    def build_api_kwargs_extras(self, *, reasoning_config: dict | None = None, model: str | None = None,
                                **context: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        # Hermes's reasoning effort (/reasoning, agent.reasoning_effort) as NanoGPT's top-level
        # ``reasoning_effort``, clamped to the levels NanoGPT lists for the model (never up: a
        # clamp moves to the nearest weaker level). Without this hook nothing was sent and every
        # model ran at its own default. Unset stays unset; "off" goes only to models that accept
        # "none" (always-thinking ones refuse it).
        extra, top = super().build_api_kwargs_extras(reasoning_config=reasoning_config, model=model, **context)
        extra, top = dict(extra or {}), dict(top or {})
        if not isinstance(reasoning_config, dict):
            return extra, top
        from agent.reasoning_effort import OPENAI_COMPAT_WIRE_EFFORTS, clamp_effort, requested_effort

        row = models_cfg.nanogpt_model(model or "")
        levels = tuple(row.get("reasoning_efforts") or ()) if row else ()
        if row is not None and not levels and not row.get("reasoning"):
            return extra, top  # NanoGPT lists no reasoning for this model
        asked = str(reasoning_config.get("effort") or "").strip().lower()
        if reasoning_config.get("enabled") is False or asked in {"none", "false", "disabled", "off"}:
            if "none" in levels:
                top["reasoning_effort"] = "none"
            return extra, top
        effort = requested_effort(reasoning_config)
        clamped = clamp_effort(effort, [lvl for lvl in levels if lvl != "none"] or OPENAI_COMPAT_WIRE_EFFORTS) if effort else None
        if clamped in OPENAI_COMPAT_WIRE_EFFORTS and clamped != "none":
            top["reasoning_effort"] = clamped
        return extra, top

    def build_extra_body(self, *, session_id: str | None = None, **context: Any) -> dict[str, Any]:
        body = dict(super().build_extra_body(session_id=session_id, **context) or {})
        # Model settings → NanoGPT provider. Auto sends nothing and NanoGPT chooses (and a
        # subscription keeps covering the request); a chosen provider is pay-as-you-go.
        routing = models_cfg.nanogpt_routing(str(context.get("model") or ""))
        if routing:
            body["provider"] = routing
        return body

    def fetch_models(self, *, api_key: str | None = None, base_url: str | None = None,
                     timeout: float = 8.0) -> list[str] | None:
        models_cfg.catalog()  # a model-list refresh is also when a stale catalog is renewed (in the background)
        accounts = nanogpt_accounts
        key = api_key or (self.resolve_api_key_secret() or ("", ""))[0]
        account = accounts.account_for_key(key)
        if account is not None and account.kind == accounts.KIND_SUBSCRIPTION and (
            not base_url or base_url.rstrip("/") == self.base_url
        ):
            # A subscription-only key cannot pay for the rest of the catalog.
            included = super().fetch_models(
                api_key=key, base_url=accounts.SUBSCRIPTION_BASE_URL, timeout=timeout)
            if included:
                return included
        return super().fetch_models(api_key=key or None, base_url=base_url, timeout=timeout)

    def fetch_account_usage(self, *, base_url: str | None = None, api_key: str | None = None):
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

        accounts = nanogpt_accounts
        key = api_key or (self.resolve_api_key_secret() or ("", ""))[0]
        if not key:
            return None
        account = accounts.account_for_key(key)
        usage = accounts.subscription_usage(key, timeout=3.5)
        funds = accounts.balance(key, timeout=3.5)
        if usage is None and funds is None:
            return None

        windows = []
        active = bool(usage and usage.get("active"))
        if active:
            for field, label in (("dailyInputTokens", "Daily input tokens"),
                                 ("weeklyInputTokens", "Weekly input tokens"),
                                 ("dailyImages", "Daily images")):
                percent = _percent(usage.get(field))
                if percent is not None:
                    windows.append(AccountUsageWindow(
                        label=label, used_percent=percent, reset_at=_reset_at(usage.get(field))))
        details = []
        if funds and funds.get("usd_balance") is not None:
            details.append(f"Pay As You Go balance: ${float(funds['usd_balance']):.2f}")
        routing = usage.get("routing") if usage and isinstance(usage.get("routing"), dict) else {}
        if routing.get("recommendedMode"):
            details.append(f"NanoGPT would bill the next request to: {routing['recommendedMode']}")
        return AccountUsageSnapshot(
            provider=self.name, source="nanogpt_api", fetched_at=datetime.now(timezone.utc),
            plan="Subscription" if active else "Pay As You Go",
            identity=f"account '{account.label}'" if account else None,
            windows=tuple(windows), details=tuple(details))


def _register_nanogpt() -> None:
    profile = NanoGPTProfile(
        name="nanogpt",
        aliases=("nano-gpt", "nano_gpt"),
        display_name="NanoGPT",
        description="NanoGPT — 600+ models across vendors, with switchable subscription / Pay As You Go keys",
        signup_url="https://nano-gpt.com",
        # Fallback when no account is saved; saved accounts are resolved by the profile.
        env_vars=nanogpt_accounts.LEGACY_ENV_VARS,
        base_url=nanogpt_accounts.BASE_URL,
        models_url=f"{nanogpt_accounts.BASE_URL}/models",
        auth_type="api_key",
        auth_handler=_nanogpt_auth_handler,
        # The output budget is per model now (get_max_tokens): a flat 65536 would make
        # NanoGPT skip every provider of a model whose ceiling is lower, and it never
        # lowers a budget to fit. The fallback for a model the catalog lacks:
        default_max_tokens=models_cfg.UNKNOWN_MODEL_OUTPUT,
        # models.dev files NanoGPT under "nano-gpt": capabilities (tools, vision,
        # reasoning) and limits for the Desktop's model details come from there.
        models_dev_id="nano-gpt",
        # OpenAI-compatible passthrough: multimodal models accept image parts,
        # including inside tool-result messages.
        supports_vision=True,
        # Cheap, vision-capable, 1M-context model for compression / titling / vision
        # helpers: keeps background work off the (much pricier) main model.
        default_aux_model="deepseek/deepseek-v4.1-flash",
        fallback_models=(
            "anthropic/claude-sonnet-5.5",
            "openai/gpt-5.6-sol",
            "google/gemini-3.1-pro-preview",
            "deepseek/deepseek-v4.1-flash",
            "moonshotai/kimi-k3.1-pro",
            "z-ai/glm-5.3-flash",
            "minimax/minimax-m3",
            "x-ai/grok-4.7",
        ),
    )
    # Inert while auto-switching is off (the default): one key in cycle order
    # means it returns None and Hermes classifies the error as it always did.
    object.__setattr__(profile, "classify_api_error", _spent_key_classifier(profile, None))
    register_provider(profile)


# ── OpenCode Zen and Go (was: model-providers/opencode-accounts) ──────────────
#
# This does not replace the built-in ``opencode-zen`` / ``opencode-go``
# profiles: it loads them from the Hermes tree, then re-registers each one as a
# subclass of its own class that only changes where the API key comes from.
# Base URLs, headers, reasoning controls and the Go usage windows stay
# Hermes's, so they keep following Hermes updates. Only OpenCode's documented
# API-key routes are used. If the built-ins cannot be loaded (a future Hermes
# moved them), account switching is skipped and the built-ins keep working.


def _opencode_auth_handler(action: str, args: Any) -> bool:
    """``hermes auth add|status opencode-zen|opencode-go`` go to the account store."""
    accounts = opencode_accounts
    if action == "add":
        import getpass

        label = getattr(args, "label", None) or input("Label for this OpenCode account (e.g. personal, work): ")
        key = getattr(args, "api_key", None) or getpass.getpass("OpenCode API key (hidden): ")
        try:
            accounts.adopt_existing_keys()
            account = accounts.add_account(label, key)
        except accounts.AccountError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Saved OpenCode account '{account.label}'. Switch to it with: hermes opencode use {account.label}")
        return True
    if action == "status":
        rows = accounts.list_accounts()
        if not rows:
            print("opencode: no accounts. Add one with: hermes opencode add <label>")
        for row in rows:
            print(f"  {'*' if row.active else ' '} {row.label:<14} {row.masked}")
        return True
    return False


class _AccountSwitching:
    """Mixed in ahead of a built-in OpenCode profile class."""

    def resolve_api_key_secret(self) -> tuple[str, str] | None:
        account = keys.usable_active(opencode_accounts.SECTION)
        if account is None:
            # No saved accounts: the built-in env var resolution. Saved but none chosen: stop.
            return keys.NO_ACTIVE_KEY if opencode_accounts.list_accounts() else None
        return account.key, account.env_var

    def seed_pool_credentials(self, *, suppressed_sources, explicitly_configured) -> list[dict]:
        # Always the active account (it is what makes Zen and Go show in the model
        # pickers); with auto-switching off that is the only row, so nothing rotates.
        return _pool_rows(opencode_accounts.SECTION, suppressed_sources)


def _load_opencode_profiles() -> list[Any]:
    module = _builtin_module("opencode-zen")
    if module is None:
        raise ImportError(f"built-in OpenCode profiles not found under {_BUNDLED_DIR}")
    found = [getattr(module, name, None) for name in ("opencode_zen", "opencode_go")]
    if any(p is None or p.name not in opencode_accounts.PROVIDERS for p in found):
        raise ImportError("built-in OpenCode profiles changed shape")
    return found


def _with_accounts(profile: Any) -> Any:
    switched = type(f"Switchable{type(profile).__name__}", (_AccountSwitching, type(profile)), {})
    clone = copy.copy(profile)
    object.__setattr__(clone, "__class__", switched)
    object.__setattr__(clone, "auth_handler", _opencode_auth_handler)
    # Hermes's own verdict always comes first; ours only acts with auto-switching on.
    object.__setattr__(clone, "classify_api_error", _spent_key_classifier(
        clone, getattr(clone, "classify_api_error", None), opencode_accounts.SECTION))
    return clone


def _register_opencode() -> None:
    try:
        for profile in _load_opencode_profiles():
            register_provider(_with_accounts(profile))
    except Exception as exc:  # noqa: BLE001 -- never take the built-in providers down with us
        logger.warning("accounts: OpenCode account switching is inactive (%s); "
                       "the built-in OpenCode providers are unchanged.", exc)


# ── OpenCode free models (Zen's ``*-free`` catalogue) ─────────────────────────
#
# Zen serves its free models only to requests carrying the OpenCode client's
# wire identity, which the transport in ``opencode_free.py`` reproduces; free
# models are anonymous, so they need no account and are unaffected by which
# account is active. See ``README.md`` for what that identity is.


try:
    import opencode_free as free_client
    from opencode_free import OpenCodeClient
except Exception as _free_exc:  # noqa: BLE001 -- the paid providers must still load
    free_client = OpenCodeClient = None
    logger.warning("accounts: the opencode-free transport did not load (%s)", _free_exc)


class OpenCodeFreeProfile(ProviderProfile):
    """Zen's free models, with Hermes keeping the agent loop and the tools."""

    def create_client(self, **client_kwargs: Any) -> Any:
        return OpenCodeClient(**client_kwargs)

    def fetch_models(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 15.0,
    ) -> list[str] | None:
        client = OpenCodeClient(
            api_key=api_key,
            base_url=base_url or self.base_url,
        )
        try:
            return client.list_models(timeout=timeout) or None
        except Exception:  # noqa: BLE001 -- catalog hooks are required to fail soft.
            return None
        finally:
            client.close()


def _register_opencode_free() -> None:
    if free_client is None:
        return
    register_provider(OpenCodeFreeProfile(
        name="opencode-free",
        aliases=("oc-free",),
        display_name="OpenCode Free",
        description="OpenCode Zen free models (no account needed), with Hermes-local tools",
        api_mode="chat_completions",
        auth_type="external_process",
        env_vars=(),
        base_url=free_client.LOGICAL_BASE_URL,
        # Hermes 0.21 routes credential-free custom clients through this seam. The
        # executable is Hermes' own Python; the provider never spawns it.
        process_command=sys.executable,
        process_command_env_vars=(),
        fallback_models=free_client.FALLBACK_MODELS,
        default_aux_model=free_client.DEFAULT_MODEL,
        model_capabilities={model: {"supports_tools": True} for model in free_client.FALLBACK_MODELS},
    ))


# ── Registration ──────────────────────────────────────────────────────────────

for _block in (_register_wrapped, _register_added, _register_nanogpt, _register_opencode, _register_opencode_free):
    try:
        _block()
    except Exception as _exc:  # noqa: BLE001 -- one block failing must not take the others down
        logger.warning("accounts: %s failed (%s)", _block.__name__, _exc)

try:
    # Repairs saved rows, takes in keys typed into Hermes's own provider settings, and
    # keeps each free-tier provider's own env var holding its active key.
    keys.sync_all()
except Exception as exc:  # noqa: BLE001 -- a locked .env must not stop the providers loading
    logger.warning("accounts: could not refresh provider env vars (%s)", exc)
