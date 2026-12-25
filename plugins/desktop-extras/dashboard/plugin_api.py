"""Read-only session details for the Desktop Context tab, at /api/plugins/desktop-extras/.

This is the Session Context feature's backend, moved here from the old ``session-context`` plugin. The URL
prefix comes from ``manifest.json``'s ``name``. Word Suggest needs no backend.

Storage: the 1.0 plugin used ``hermes_state.SessionDB`` and its private helpers (``get_compression_lineage``,
``_read_all``). Hermes has since moved session storage behind the storage interface (``persistence_assembly``)
and reduced ``hermes_state`` to a compatibility module that no longer carries those helpers, so the 1.0 routes
failed with AttributeError. This version reads through the interface instead. The JSON the routes return is
unchanged, so the Desktop half did not have to change. See the "hermes_state deprecated" section of
hermes-agent/website/docs/developer-guide/plugins/index.md.

Handlers are plain ``def`` so FastAPI runs them in a worker thread: a large transcript must not hold up the
gateway's event loop.
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

router = APIRouter()

_TOKEN_FIELDS = ("input", "output", "reasoning", "cache_read", "cache_write")


def _tokens(row: dict[str, Any]) -> dict[str, int]:
    return {name: int(row.get(f"{name}_tokens") or 0) for name in _TOKEN_FIELDS}


def _cost(row: dict[str, Any]) -> float:
    """What was billed when the provider reported it, else Hermes's estimate."""
    return float(row.get("actual_cost_usd") or row.get("estimated_cost_usd") or 0.0)


def _session_row(store, session_id: str) -> Optional[dict[str, Any]]:
    record = store.sessions.get(session_id)
    # as_session_row() is the same dict the old SessionDB.get_session returned, so the field names below are
    # the stored column names.
    return None if record is None else record.as_session_row()


def _lineage(store, session_id: str) -> list[dict[str, Any]]:
    """Every stored row of one conversation, oldest first. Compressing a long chat continues it under a new
    id, and its usage is spread over those rows."""
    resolved = store.sessions.resolve_id(session_id) or session_id
    # tip() returns its input when nothing continued the chat; lineage() returns () for an unknown id.
    ids = store.lineage.lineage(store.lineage.tip(resolved))
    rows = [row for row in (_session_row(store, sid) for sid in ids) if row]
    if not rows:
        raise HTTPException(status_code=404, detail=f"No stored session '{session_id}'")
    return rows


def _messages(store, tip_id: str) -> list[dict[str, Any]]:
    """The active rows of the whole compression lineage, root to tip (the old
    ``get_messages(tip, include_ancestors=True)``)."""
    from persistence.conversation.messages import TranscriptRead

    rows = store.messages.read_transcript(tip_id, TranscriptRead(include_lineage=True))
    return [row.as_wire_row() for row in rows]


def _model_usage(store, ids: list[str]) -> list[dict[str, Any]]:
    """Per-model totals: shows what a mid-chat model switch or a side task cost.

    The storage interface has no per-session reader for the ``session_model_usage`` attribution table (only
    store-wide analytics), so this one read goes to the database file directly. It uses a read-only
    connection, so it cannot write to or lock the store for Hermes's own writer. The caller treats any failure
    as "no breakdown", as 1.0 did for older stores without the table.
    """
    from persistence_assembly import store_location

    path: Optional[Path] = store_location(store.scope)
    if path is None or not path.exists():
        return []
    # A raw "file:{path}?mode=ro" would cut the path at a '?' or '#'; as_uri() percent-encodes them.
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"""SELECT model, billing_provider, task, SUM(api_call_count), SUM(input_tokens), SUM(output_tokens),
                       SUM(reasoning_tokens), SUM(cache_read_tokens), SUM(cache_write_tokens),
                       SUM(COALESCE(NULLIF(actual_cost_usd, 0), estimated_cost_usd, 0))
                  FROM session_model_usage WHERE session_id IN ({marks})
                 GROUP BY model, billing_provider, task ORDER BY MIN(first_seen)""", ids).fetchall()
    finally:
        conn.close()
    return [{"model": r[0] or "", "provider": r[1] or "", "task": r[2] or "", "calls": int(r[3] or 0),
             "tokens": {"input": int(r[4] or 0), "output": int(r[5] or 0), "reasoning": int(r[6] or 0),
                        "cache_read": int(r[7] or 0), "cache_write": int(r[8] or 0)},
             "cost_usd": float(r[9] or 0.0)} for r in rows]


def build_summary(store, session_id: str) -> dict[str, Any]:
    rows = _lineage(store, session_id)
    first, tip = rows[0], rows[-1]
    ids = [row["id"] for row in rows]

    tokens = {name: sum(_tokens(row)[name] for row in rows) for name in _TOKEN_FIELDS}
    # Hermes stores input without the cached part, so the four add up to what was processed.
    tokens["total"] = tokens["input"] + tokens["output"] + tokens["cache_read"] + tokens["cache_write"]

    messages = _messages(store, tip["id"])
    counts: dict[str, int] = {}
    listing = []
    for message in messages:
        role = str(message.get("role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
        listing.append({"id": message.get("id"), "session_id": message.get("session_id"), "role": role,
                        "timestamp": message.get("timestamp"), "tool_name": message.get("tool_name") or "",
                        "chars": len(message.get("content") or "")})
    stamps = [m["timestamp"] for m in listing if m["timestamp"]]

    try:
        models = _model_usage(store, ids)
    except Exception:  # an older store without the per-model table still gets the totals
        models = []
    return {
        "session": {"id": tip["id"], "root_id": first["id"], "segments": len(rows), "title": tip.get("title") or "",
                    "provider": tip.get("billing_provider") or "", "model": tip.get("model") or "",
                    "source": first.get("source") or "", "cwd": tip.get("cwd") or "",
                    "created_at": first.get("started_at"),
                    "last_activity_at": max([tip.get("last_activity_at") or 0, *stamps]) or None},
        "tokens": tokens,
        "cost": {"usd": sum(_cost(row) for row in rows), "status": tip.get("cost_status") or "",
                 "billed": any(row.get("actual_cost_usd") for row in rows)},
        "api_calls": sum(int(row.get("api_call_count") or 0) for row in rows),
        "counts": {"total": len(listing), **counts},
        "system_prompt": tip.get("system_prompt") or "",
        "models": models,
        "messages": listing,
    }


def message_detail(store, session_id: str, message_id: int) -> dict[str, Any]:
    tip = _lineage(store, session_id)[-1]
    for message in _messages(store, tip["id"]):
        if message.get("id") == message_id:
            return {"id": message_id, "role": message.get("role"), "content": message.get("content") or "",
                    "reasoning": message.get("reasoning") or message.get("reasoning_content") or "",
                    "tool_name": message.get("tool_name") or "", "tool_calls": message.get("tool_calls"),
                    "finish_reason": message.get("finish_reason") or "", "timestamp": message.get("timestamp")}
    raise HTTPException(status_code=404, detail=f"No message {message_id} in session '{session_id}'")


def _with_store(fn, *args):
    """Run ``fn(store, *args)`` on a read-only handle to the requesting profile's store.

    A reader never creates, migrates or repairs the store, which suits routes that only look. The old
    ``SessionDB()`` would create an empty store for a profile that had none; here that profile gets the same
    404 an unknown session gets. The plugin host sets the request's profile home, so ``profile_scope()``
    names the right profile.
    """
    from persistence import StoreContention
    from persistence_assembly import open_persistence_reader, profile_scope, store_exists

    scope = profile_scope()
    if not store_exists(scope):
        raise HTTPException(status_code=404, detail="This profile has no stored sessions yet")
    try:
        with open_persistence_reader(scope.profile_dir) as store:
            return fn(store, *args)
    except StoreContention as exc:
        # The core dashboard answers 503 for a store another connection is holding; do the same, so the tab
        # can show "try again" rather than a server error.
        raise HTTPException(status_code=503, detail="The session store is busy; try again") from exc


@router.get("/session")
def session(id: str = Query(..., min_length=1, max_length=200)):  # noqa: A002 - the query parameter name
    return _with_store(build_summary, id)


@router.get("/message")
def message(session: str = Query(..., min_length=1, max_length=200), id: int = Query(...)):  # noqa: A002
    return _with_store(message_detail, session, id)


# ── Prompt control: which parts of the prompt are sent ───────────────────────


def _prompt_control():
    """prompt_control.py from the plugin's folder. Hermes loads this file on its own, so there is no package to
    import it from; both copies read the same settings file."""
    name = "_desktop_extras_prompt_control"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent.parent / "prompt_control.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def _stored_prompt(session_id: str) -> str:
    """The system prompt Hermes built for this chat, or '' for a chat that has not started."""
    try:
        return _with_store(lambda store: _lineage(store, session_id)[-1].get("system_prompt") or "")
    except HTTPException as exc:
        if exc.status_code == 404:
            return ""
        raise


def build_prompt_state(session_id: str = "") -> dict[str, Any]:
    pc = _prompt_control()
    own, rule = pc.rule_for(session_id)
    prompt = _stored_prompt(session_id) if session_id else ""
    return {"own": own, "rule": {**rule, "off_now": sorted(pc.parts_off(rule))}, "all": pc.load_settings()["all"],
            "known": bool(prompt), "parts": pc.describe(prompt)}


class PromptBody(BaseModel):
    session: str = ""          # the chat the page shows
    scope: str = "all"         # all | chat
    send: str = "all"          # all | none | custom
    off: list[str] = []
    reset: bool = False        # scope chat: follow the "All chats" choice again


@router.get("/prompt")
def prompt_state(session: str = Query("", max_length=200)):
    return build_prompt_state(session)


@router.post("/prompt")
def save_prompt_state(body: PromptBody):
    if body.scope not in ("all", "chat") or (body.scope == "chat" and not body.session):
        raise HTTPException(status_code=400, detail="Open a chat first to choose for that chat only.")
    pc = _prompt_control()
    try:
        pc.save_rule(None if body.reset and body.scope == "chat" else {"send": body.send, "off": body.off},
                     body.session if body.scope == "chat" else "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return build_prompt_state(body.session)
