"""Routes for the Desktop key menu, at /api/plugins/accounts/.

No route returns or accepts key material: keys are named by label and shown
masked. Handlers are plain ``def`` so FastAPI runs them off the event loop.

The menu lists every provider with saved keys, the paid ones (``nanogpt``,
``opencode``) included. They come back with ``manual: true`` so the menu can
say that auto-switching is off by design until the user turns it on.
"""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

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


def _session_provider(session_id: str) -> str:
    if not session_id:
        return ""
    try:
        from hermes_state import SessionDB

        db = SessionDB()
        try:
            resolved = db.resolve_session_id(session_id) or session_id
            row = db.get_session(db.get_compression_tip(resolved) or resolved) or {}
        finally:
            db.close()
        return str(row.get("billing_provider") or "").strip().lower()
    except Exception:
        return ""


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
        return f"Removed {name} key '{store.remove_key(name, body.label).label}'."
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
