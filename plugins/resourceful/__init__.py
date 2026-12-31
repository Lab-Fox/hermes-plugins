"""resourceful v1.2.0 — Hermes v1.1+ Python SDK plugin.

Nudges the agent to use what is already installed and to look things up:
* A cache-safe standing rules section in the system prompt.
* Per-turn context hints naming matching installed skills, plugin/MCP tools,
  connectors, and web search suggestions.
* Per-tool-result stuck detection attaching a search nudge when a tool fails
  repeatedly, reset automatically after any research tool runs.
* Deterministic session cleanup on ``session.close``.

Local word matching only: no model calls, no network, nothing stored on disk.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from hermes_sdk import (
    CommandContext,
    HookContext,
    Plugin,
    Services,
    SetupContext,
    session,
    tool,
    turn,
)
from hermes_sdk.hooks import (
    AddContext,
    ReplaceResult,
    SessionClosing,
    ToolFinished,
    ToolResultReady,
    TurnInput,
)
from hermes_sdk.surface import PromptSession

from . import resourceful_core as core

logger = logging.getLogger(__name__)

_WEB_TOOL_ORDER = ("net_search", "web_search")
# Always in view and used constantly: suggesting them is noise.
_PLAIN_TOOLS = frozenset({
    "terminal", "read_file", "write_file", "patch", "search_files", "memory", "clarify",
    "todo", "todo_list", "skills_list", "skill_view", "skill_manage", "web_search",
    "web_extract", "tool_search", "tool_describe", "tool_call", "send_message",
    "manage_connections",
})
_QUIET_TOOLSETS = frozenset({
    "desktop_ui", "onboarding", "project", "catalog", "clarify", "memory", "todo", "skills",
    "file", "session_search", "terminal", "web", "browser", "vision", "delegation",
    "code_execution", "cronjob", "context_engine",
})
_BUILTIN_TOOLSETS = _QUIET_TOOLSETS | frozenset({"computer_use", "image_gen", "desktop"})
_CATALOG_TTL = 300.0


@dataclass
class _Catalog:
    at: float = 0.0
    index: core.Index | None = None
    features: core.Features = field(default_factory=core.Features)
    extra_tools: list[core.Item] = field(default_factory=list)


class _ResourcefulState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._catalog = _Catalog()
        self.hinter = core.TurnHinter()
        self.tracker = core.StuckTracker()

    def clear(self) -> None:
        with self._lock:
            self._catalog = _Catalog()
            self.hinter = core.TurnHinter()
            self.tracker = core.StuckTracker()

    def catalog(self, services: Services) -> _Catalog:
        with self._lock:
            if self._catalog.index is not None and time.monotonic() - self._catalog.at < _CATALOG_TTL:
                return self._catalog

        items: list[core.Item] = []
        try:
            for sk in services.skills():
                if sk.enabled and sk.name:
                    items.append(core.Item("skill", sk.name, sk.description or "", sk.category or ""))
        except Exception as exc:
            logger.debug("resourceful: skills catalog unavailable: %s", exc)

        tools: list[core.Item] = []
        extra_tools: list[core.Item] = []
        names: set[str] = set()
        try:
            inv = services.inventory()
            for entry in inv.tools:
                names.add(entry.name)
                if entry.name in _PLAIN_TOOLS or entry.toolset in _QUIET_TOOLSETS:
                    continue
                item = core.Item("tool", entry.name, entry.description or "")
                tools.append(item)
                if entry.toolset not in _BUILTIN_TOOLSETS or entry.name.startswith("mcp_"):
                    extra_tools.append(item)
        except Exception as exc:
            logger.debug("resourceful: tool inventory unavailable: %s", exc)

        features = core.Features(
            web_tools=tuple(n for n in _WEB_TOOL_ORDER if n in names),
            tool_search=("tool_search" in names),
            connectors=("manage_connections" in names),
        )
        fresh = _Catalog(
            at=time.monotonic(),
            index=core.Index(items + tools),
            features=features,
            extra_tools=extra_tools,
        )
        with self._lock:
            self._catalog = fresh
        return fresh


_STATE = _ResourcefulState()
plugin = Plugin()


def _off(value: object) -> bool:
    return value is False or str(value).strip().lower() in ("false", "off", "0", "no", "disabled")


def _options(services: Services) -> core.Options:
    try:
        suggest = services.settings.get("suggest_installed", True)
        search = services.settings.get("suggest_search", True)
        stuck = services.settings.get("stuck_notes", True)
        never = services.settings.get("never_suggest", [])
    except Exception:
        return core.Options()
    return core.Options(
        suggest=not _off(suggest),
        search=not _off(search),
        stuck=not _off(stuck),
        never=frozenset(str(n).strip().lower() for n in (never if isinstance(never, list) else [])),
    )


def _render_rules(_session: PromptSession, services: Services) -> str:
    cat = _STATE.catalog(services)
    return core.standing_rules(cat.features, cat.extra_tools)


plugin.system_prompt_section("resourceful.rules", _render_rules, max_chars=3000)


@plugin.setup
def setup(ctx: SetupContext) -> None:
    _STATE.clear()
    ctx.on_cleanup(_STATE.clear)


@plugin.on(turn.before_start)
def on_turn_start(ctx: HookContext, event: TurnInput) -> AddContext | None:
    raw = event.user_message
    if not isinstance(raw, str):
        parts = raw if isinstance(raw, list) else []
        raw = " ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
    try:
        options = _options(ctx.services)
        if not (options.suggest or options.search):
            return None
        cat = _STATE.catalog(ctx.services)
        with _STATE._lock:
            text = _STATE.hinter.hint(
                str(event.session_id or ""), raw, cat.index, cat.features, options
            )
    except Exception as exc:
        logger.debug("resourceful: turn hint failed: %s", exc)
        return None
    return AddContext(text) if text else None


@plugin.on(tool.transform_result)
def on_tool_result(ctx: HookContext, event: ToolResultReady) -> ReplaceResult | None:
    if not isinstance(event.result, str):
        return None
    try:
        web_tools = _STATE.catalog(ctx.services).features.web_tools
        conv = str(event.conversation_id or event.session_id or "")
        args = dict(event.args) if isinstance(event.args, dict) else {}
        with _STATE._lock:
            nudge = _STATE.tracker.observe(
                conv,
                event.tool_name or "",
                args,
                event.result,
                str(event.status or ""),
                str(event.error_message or ""),
                web_tools,
            )
        if nudge and not _options(ctx.services).stuck:
            nudge = None
    except Exception as exc:
        logger.debug("resourceful: stuck check failed: %s", exc)
        return None
    return ReplaceResult(core.attach(event.result, nudge)) if nudge else None


@plugin.on(tool.finished)
def on_tool_finished(ctx: HookContext, event: ToolFinished) -> None:
    if event.tool_name in core.RESEARCH_TOOLS:
        conv = str(event.conversation_id or event.session_id or "")
        with _STATE._lock:
            _STATE.tracker.reset(conv)


@plugin.on(session.close)
def on_session_close(ctx: HookContext, event: SessionClosing) -> None:
    sid = str(event.session_id or "")
    if sid:
        with _STATE._lock:
            _STATE.hinter.forget(sid)
            _STATE.tracker.forget(sid)


@plugin.command(
    "resourceful",
    description="Show Resourceful hint settings and indexed skill/tool counts",
    args_hint="[status]",
    argument_mode="options",
)
def cmd_resourceful(ctx: CommandContext, raw_args: str) -> str:
    opts = _options(ctx.services)
    cat = _STATE.catalog(ctx.services)
    with _STATE._lock:
        active_sessions = len(_STATE.hinter.sessions)
    never = ", ".join(sorted(opts.never)) if opts.never else "(none)"
    return (
        f"Resourceful v1.3.0 (active)\n"
        f"  Per-turn hints: {'on' if opts.suggest else 'off'} | Search nudges: {'on' if opts.search else 'off'} | Stuck nudges: {'on' if opts.stuck else 'off'}\n"
        f"  Indexed items:  {len(cat.index.items) if cat.index else 0} skill(s)/tool(s) | Web tools: {', '.join(cat.features.web_tools) or '(none)'}\n"
        f"  Ignored names:  {never}\n"
        f"  Tracked chats:  {active_sessions}"
    )
