"""Routes for the Desktop key menu, at /api/plugins/accounts/.

No route returns key material: keys are named by label and shown masked. The
one route that accepts a key is ``POST /add`` (the settings page's add form); it
goes straight to ``.env`` and is never logged or echoed. Handlers are plain
``def`` so FastAPI runs them off the event loop.

The menu lists every provider with saved keys, the paid ones (``nanogpt``,
``opencode``) included. They come back with ``manual: true`` so the menu can
say that auto-switching is off by design until the user turns it on.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

logger = logging.getLogger(__name__)
router = APIRouter()
_PLUGIN_DIR = Path(__file__).resolve().parent.parent


def _load_commands():
    """The same handlers `hermes keys` and /keys use, loaded by path.

    A unique module name: a bare ``import commands`` would pick up whichever
    plugin put a ``commands.py`` on sys.path first.
    """
    name = "_accounts_plugin_keys_commands"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, _PLUGIN_DIR / "keys_commands.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


commands = _load_commands()


def _pool_state(provider: str) -> dict[str, dict[str, Any]]:
    """label -> why Hermes is resting that key, for keys its pool(s) have benched.

    OpenCode's section feeds two pools (Zen and Go): a key resting in either is shown resting.
    """
    try:
        from agent.credential_pool import load_pool
    except Exception:
        return {}
    try:
        from agent.credential_pool import _exhausted_until  # when Hermes will try the key again
    except Exception:
        _exhausted_until = None
    state = {}
    now = time.time()
    for pool_name in commands._keys().pool_providers(provider):
        try:
            entries = load_pool(pool_name).entries()
        except Exception:
            continue
        for entry in entries:
            if getattr(entry, "last_status", None) != "exhausted":
                continue
            until = None
            if _exhausted_until is not None:
                try:
                    until = _exhausted_until(entry, sole_credential=len(entries) == 1)
                except Exception:
                    until = None
            if until is not None and until <= now:
                continue  # the rest is over; Hermes uses the key again on its next pick
            state[entry.label] = {"resting": True, "code": getattr(entry, "last_error_code", None),
                                  "since": getattr(entry, "last_status_at", None), "until": until}
    return state


_session_warned = False


def _session_row(session_id: str) -> dict[str, Any]:
    """The stored row of the chat (its newest part, when it was compressed), or {}.

    Through Hermes's storage interface: ``hermes_state.SessionDB`` lost ``get_compression_tip`` in Hermes 1.1,
    and the menu then showed the default provider in every chat. Failures are logged once, not hidden.
    """
    global _session_warned
    if not session_id:
        return {}
    try:
        from persistence_assembly import open_persistence_reader, profile_scope, store_exists

        scope = profile_scope()
        if not store_exists(scope):
            return {}
        with open_persistence_reader(scope.profile_dir) as store:
            resolved = store.sessions.resolve_id(session_id) or session_id
            record = store.sessions.get(store.lineage.tip(resolved) or resolved)
            return dict(record.as_session_row()) if record is not None else {}
    except Exception as exc:  # noqa: BLE001 - the page still works with the default model
        if not _session_warned:
            _session_warned = True
            logger.warning("accounts: cannot read the current chat's provider and model (%s: %s); showing the "
                           "default ones", type(exc).__name__, exc)
        return {}


def _session_provider(session_id: str) -> str:
    return str(_session_row(session_id).get("billing_provider") or "").strip().lower()


def _default_provider() -> str:
    try:
        from hermes_cli.config import load_config

        return str((load_config().get("model") or {}).get("provider") or "").strip().lower()
    except Exception:
        return ""


_KIND_NOTES = {"subscription": "subscription only", "paygo": "pay as you go", "mixed": "subscription, then balance"}


def _display_names() -> dict[str, str]:
    catalog = commands._catalog()
    return {entry.name: entry.display_name for entry in (*catalog.ADDED, *catalog.MANUAL)}


def _provider_row(store, name: str, label: str) -> dict[str, Any]:
    keys = store.list_keys(name)
    resting = _pool_state(name) if keys else {}
    # The key requests go out on now: the first one in cycle order that Hermes is not resting.
    using = next((k.label for k in store.cycle_order(name) if k.label not in resting), "")
    return {
        "name": name, "auto": store.auto_cycle(name), "using": using,
        # Keys saved but none chosen (or the chosen one was deleted in Hermes): not "all limited".
        "none_chosen": bool(keys) and not store.cycle_order(name),
        "manual": not store.policy(name).auto_default,
        "label": label,
        "keys": [{"label": k.label, "masked": k.masked, "active": k.active, "skip": k.skip,
                  **({"kind": _KIND_NOTES[k.kind]} if k.kind in _KIND_NOTES else {}),
                  **resting.get(k.label, {"resting": False})} for k in keys],
    }


def build_state(session_id: str = "") -> dict[str, Any]:
    store = commands._keys()
    manual_names = {entry.name: entry.display_name for entry in commands._catalog().MANUAL}
    listing = [_provider_row(store, name, manual_names.get(name, name)) for name in store.providers_with_keys()]
    current = _session_provider(session_id) or _default_provider()
    known = {p["name"] for p in listing}
    if current not in known:
        # A session records "token-harbor"-style aliases as typed, and OpenCode
        # sessions record "opencode-zen" / "opencode-go": map them to the section.
        try:
            current = commands.resolve_provider(current)
        except Exception:
            current = ""
    return {"current": current if current in known else "", "providers": listing, "now": time.time()}


class UseBody(BaseModel):
    provider: str
    label: str


class AutoBody(BaseModel):
    provider: str
    on: bool


def _guard(fn, *args):
    try:
        return fn(*args)
    except commands._keys().KeyError_ as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/state")
def state(session: str = Query("", max_length=200)):
    return build_state(session)


@router.post("/use")
def use(body: UseBody):
    return {"message": _guard(commands.use, body.provider, body.label), **build_state()}


@router.post("/auto")
def auto(body: AutoBody):
    return {"message": _guard(commands.auto, body.provider, "on" if body.on else "off"), **build_state()}


# ── Settings → Plugins → Accounts ────────────────────────────────────────────
# Everything `hermes keys`, `hermes nanogpt` and `hermes opencode` do, for the Desktop settings page.
# Adding a key is the one route that receives key material: it goes straight into the store (which keeps
# it in .env, as `hermes keys add` does) and is never logged, echoed or returned. Nothing here contacts a
# provider unless the user clicks for it: NanoGPT's billing kind is detected on add only when "Detect" is
# chosen (the same check `hermes nanogpt add` runs), and the quota check runs only from its button.


def build_settings() -> dict[str, Any]:
    """Every provider with switchable keys, saved keys or not, for the settings page."""
    store = commands._keys()
    names = _display_names()
    providers = []
    for name, (signup, note) in commands.supported().items():
        row = _provider_row(store, name, names.get(name, name))
        row.update(signup=signup, note=note)
        providers.append(row)
    return {"providers": providers, "show_paid": store.show_paid(), "now": time.time()}


def _done(message: str) -> dict[str, Any]:
    return {"message": message, **build_settings()}


class AddBody(BaseModel):
    provider: str
    label: str
    secret: str
    kind: str = "detect"  # NanoGPT only: detect | subscription | paygo | mixed


class RenameBody(BaseModel):
    provider: str
    old: str
    new: str


class LabelBody(BaseModel):
    provider: str
    label: str


class SkipBody(BaseModel):
    provider: str
    label: str
    on: bool


class ModelsBody(BaseModel):
    mode: str


_MAX_SECRET = 1000
_NANOGPT_KINDS = ("subscription", "paygo", "mixed")


def _add(body: AddBody) -> str:
    store = commands._keys()
    name = commands.resolve_provider(body.provider)
    secret = (body.secret or "").strip()
    if not secret or len(secret) > _MAX_SECRET or any(c.isspace() for c in secret):
        raise store.KeyError_("That does not look like an API key (empty, too long, or has spaces in it).")
    meta = None
    if name == "nanogpt" and body.kind in _NANOGPT_KINDS:
        meta = {"kind": body.kind}  # chosen by hand: NanoGPT is not asked
    key = store.add_key(name, body.label, secret, meta)
    if key.active:
        # A provider's first key: load its model list now, as `use` does, so the picker has models.
        commands._refresh_catalogs(store.pool_providers(name))
    first = " It is the one Hermes starts with." if key.active else ""
    return f"Saved {name} key '{key.label}' ({key.masked}).{first}"


def _named(provider: str) -> str:
    """The provider's section; a paid one first takes in keys an older setup left in .env, as the CLI does."""
    store = commands._keys()
    name = commands.resolve_provider(provider)
    if not store.policy(name).auto_default:
        store.adopt_existing_keys(name)
    return name


@router.get("/settings")
def settings():
    return build_settings()


@router.post("/add")
def add(body: AddBody):
    return _done(_guard(_add, body))


@router.post("/rename")
def rename(body: RenameBody):
    def run():
        store = commands._keys()
        name = _named(body.provider)
        return f"Renamed to '{store.rename_key(name, body.old, body.new).label}'."
    return _done(_guard(run))


@router.post("/remove")
def remove(body: LabelBody):
    def run():
        store = commands._keys()
        name = _named(body.provider)
        message = f"Removed {name} key '{store.remove_key(name, body.label).label}'."
        if store.list_keys(name) and store.active_key(name) is None:
            # Paid providers never move onto another key by themselves (see _fallback_label).
            message += " No key is in use for it now: choose one with 'Use this key'."
        return message
    return _done(_guard(run))


@router.post("/settings/use")
def settings_use(body: UseBody):
    return _done(_guard(commands.use, body.provider, body.label))


@router.post("/settings/auto")
def settings_auto(body: AutoBody):
    return _done(_guard(commands.auto, body.provider, "on" if body.on else "off"))


@router.post("/skip")
def skip(body: SkipBody):
    return _done(_guard(commands.skip, body.provider, body.label, "on" if body.on else "off"))


@router.post("/models")
def models(body: ModelsBody):
    return _done(_guard(commands.models, body.mode))


def _load_sibling(name: str, filename: str):
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, _PLUGIN_DIR / filename)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


@router.post("/nanogpt/check")
def nanogpt_check(body: LabelBody):
    """Quota and balance for one NanoGPT key: two read-only requests to NanoGPT, on click only."""
    nano = _load_sibling("_accounts_plugin_nanogpt_commands", "nanogpt_commands.py")
    message = _guard(nano.render_status, body.label or None)
    return _done(message)


@router.get("/opencode/free")
def opencode_free():
    """The OpenCode Zen free models (no account, no key sent), on click only."""
    oc = _load_sibling("_accounts_plugin_opencode_commands", "opencode_commands.py")
    return {"message": oc.render_free()}


# ── Settings → Plugins → Accounts → Model settings ───────────────────────────
# Context window, max output, sampling (temperature, top_p, ...) and, on NanoGPT, the provider
# that serves the model. The store and the request hook are accounts_models in the model-provider
# half. Nothing here contacts a provider except the two NanoGPT lookups the page asks for (the
# public model catalog and one model's provider list); no key is sent with either.


def _models_cfg():
    return commands._module("accounts_models")


def _session_model(session_id: str) -> tuple[str, str]:
    row = _session_row(session_id)
    return str(row.get("billing_provider") or "").strip().lower(), str(row.get("model") or "").strip()


def _default_model() -> tuple[str, str, str]:
    try:
        from hermes_cli.config import load_config

        cfg = load_config().get("model") or {}
        if isinstance(cfg, str):
            return "", cfg, ""
        return (str(cfg.get("provider") or "").strip().lower(), str(cfg.get("default") or "").strip(),
                str(cfg.get("base_url") or "").strip())
    except Exception:
        return "", "", ""


def _hermes_context(provider: str, model: str) -> int | None:
    """What Hermes resolves for the model (overrides included), within 4 seconds."""
    import concurrent.futures

    def resolve():
        from agent.model_metadata import get_model_context_length
        from providers import get_provider_profile

        profile = get_provider_profile(provider)
        base_url = getattr(profile, "base_url", "") if profile else ""
        return get_model_context_length(model, base_url=base_url or "", provider=provider)

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="accounts-ctx")
    try:
        return pool.submit(resolve).result(timeout=4)
    except Exception:
        return None
    finally:
        pool.shutdown(wait=False)


def build_model_settings(provider: str = "", model: str = "", session: str = "",
                         live_model: str = "") -> dict[str, Any]:
    cfg = _models_cfg()
    session_provider, session_model = _session_model(session)
    default_provider, default_model, _ = _default_model()
    live = (live_model if isinstance(live_model, str) else "").strip()
    if live:
        current_model = live
        current_provider = session_provider or default_provider
    elif session_model:
        current_provider, current_model = session_provider, session_model
    else:
        current_provider, current_model = default_provider, default_model
    provider = (provider or current_provider or default_provider).strip().lower()
    model = (model or current_model).strip()
    if provider and not model:
        model = default_model if provider == default_provider else ""
    own, default = cfg.saved(provider, model) if model else ({}, cfg.saved("", "")[1])
    override = cfg.context_override(provider, model) if model else None
    row = cfg.nanogpt_model(model) if provider == cfg.NANOGPT and model else None
    resolved = _hermes_context(provider, model) if provider and model else None
    detected: dict[str, Any] = {
        "context": (row or {}).get("context") or (resolved if not override else None),
        "context_source": "NanoGPT" if row and row.get("context") else "Hermes",
        "effective_context": resolved,
        "auto_max_output": cfg.auto_max_output(provider, model) if model else None,
        "model_max_output": cfg.model_output_ceiling(provider, model) if model else None,
        "effective_max_output": cfg.max_output(provider, model) if model else None,
    }
    if row:
        detected.update(name=row.get("name"), reasoning_efforts=row.get("reasoning_efforts") or [],
                        vision=row.get("vision"), tools=row.get("tools"),
                        subscription=row.get("subscription"), pricing=row.get("pricing") or {})
    active_kind = ""
    if provider == cfg.NANOGPT:
        key = commands._keys().usable_active("nanogpt")
        active_kind = key.kind if key else ""
    return {
        "provider": provider, "model": model,
        "current": {"provider": current_provider, "model": current_model},
        "default_model": {"provider": default_provider, "model": default_model},
        "detected": detected,
        "context_override": override,
        "saved": own, "defaults": default,
        "customised": cfg.customised(),
        "fields": [{"name": n, "low": lo, "high": hi, "whole": kind is int} for n, (lo, hi, kind) in cfg.SAMPLING.items()],
        "nanogpt": {"active_key_kind": active_kind, "catalog_age": cfg.catalog_age(),
                    "catalog_known": bool(cfg.catalog())} if provider == cfg.NANOGPT else None,
        "now": time.time(),
    }


class ModelSettingsBody(BaseModel):
    provider: str = ""
    model: str = ""
    scope: str = "model"                # model | default
    values: dict = {}
    context_window: int | None = None   # model scope; None = Auto
    set_context: bool = False           # only then is context_window applied
    session: str = ""                   # the open chat, so the answer still says which model it uses
    live_model: str = ""                # live model selected in the Desktop composer (even before 1st message)
    view_provider: str = ""             # the model the page shows, when another one was reset from the list
    view_model: str = ""


def _models_guard(fn, *args):
    cfg = _models_cfg()
    try:
        return fn(*args)
    except cfg.SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/model-settings")
def model_settings(provider: str = Query("", max_length=80), model: str = Query("", max_length=300),
                   session: str = Query("", max_length=200), live_model: str = Query("", max_length=300)):
    return build_model_settings(provider, model, session, live_model)


@router.post("/model-settings")
def save_model_settings(body: ModelSettingsBody):
    cfg = _models_cfg()
    provider, model = body.provider.strip().lower(), body.model.strip()

    def run():
        if body.set_context:
            cfg.clean_context(body.context_window)  # before anything is written: a bad number saves nothing
        cfg.save_settings(provider, model, body.scope, body.values or {})
        if body.scope == "model" and body.set_context and provider and model:
            cfg.set_context_override(provider, model, body.context_window)
    _models_guard(run)
    shown = (body.view_provider, body.view_model) if body.view_model else (provider, model)
    return {"message": "Saved. New requests use it at once.", **build_model_settings(*shown, body.session, body.live_model)}


@router.get("/model-settings/models")
def model_settings_models(provider: str = Query("", max_length=80)):
    """Model ids for the page's model field: NanoGPT's catalog, else Hermes's cached list (no network)."""
    cfg = _models_cfg()
    name = provider.strip().lower()
    if name == cfg.NANOGPT:
        rows = cfg.catalog()
        seen, items = set(), []
        for mid, row in sorted(rows.items()):
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            items.append({"id": row["id"], "name": row.get("name") or row["id"],
                          "context": row.get("context"), "subscription": row.get("subscription")})
        return {"provider": name, "models": items}
    try:
        from hermes_cli.models import cached_provider_model_ids

        ids = cached_provider_model_ids(name) or []
    except Exception:
        ids = []
    return {"provider": name, "models": [{"id": i, "name": i} for i in ids[:2000]]}


@router.get("/nanogpt/providers")
def nanogpt_model_providers(model: str = Query(..., max_length=300), refresh: bool = False):
    """Who serves one NanoGPT model, with prices and limits: one public request, on click only."""
    cfg = _models_cfg()
    try:
        return cfg.nanogpt_providers(model, refresh=refresh)
    except cfg.SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - say what failed; the page keeps working
        raise HTTPException(status_code=502, detail=f"NanoGPT did not answer the provider list ({exc}).") from exc


@router.post("/nanogpt/catalog/refresh")
def nanogpt_catalog_refresh():
    """Re-read NanoGPT's public model catalog now (context windows, output limits, reasoning levels)."""
    ok = _models_cfg().refresh_catalog()
    return {"ok": ok, "message": "NanoGPT's model list is up to date." if ok else "NanoGPT's model list could not be read; the saved copy stays."}
