"""Prompt control: choose which parts of Hermes's prompt are sent to the AI, for all chats or for one.

Hermes builds one long system prompt (persona, tool rules, skills, memory, workspace ...), sends the definitions of
its tools beside it, and adds notes to your messages (recalled memories, plugin hints). The Context tab lists those
parts with a tick each. This module does the sending side:

* ``segment`` names the parts of a system prompt. Hermes joins them without labels, so they are recognised by
  Hermes's own texts, read from the running Hermes, and by the fixed order Hermes writes them in. The order matters:
  a project's AGENTS.md or your persona may contain the very headings Hermes uses.
* ``request_middleware`` takes the unticked parts out of each request, for every API format Hermes speaks.
* ``remember_message`` notes where your own text ends in each message, so notes added after it can be removed exactly.

Nothing stored in the chat changes: ticking a part again sends it again from the next message on. Scheduled jobs and
subagents always get their full prompt. Any failure sends the request as Hermes made it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

PLUGIN_NAME = "desktop-extras"

# (id, label, what it is). The order is the one the Context tab shows.
SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("identity", "Persona", "Who the AI is: your SOUL.md, or Hermes's default persona."),
    ("help", "Help about Hermes", "Where to look things up when you ask about Hermes itself."),
    ("workflow", "Working rules", "Finish the job, use tools in parallel, when to save memories and skills, steering."),
    ("tool_rules", "Tool use rules", "Must use tools, must verify, must not guess."),
    ("coding", "Coding rules", "How to work in a codebase. Only present in a project folder."),
    ("project", "Project files", "AGENTS.md, CLAUDE.md and similar files from the chat's folder."),
    ("workspace", "Workspace snapshot", "Git branch, recent commits and test commands of the chat's folder."),
    ("platform", "App instructions", "How to format replies and show files in the Hermes app, your computer's details."),
    ("skills", "Skills list", "Names and descriptions of the installed skills."),
    ("memory", "Memory", "The AI's saved notes (MEMORY.md)."),
    ("user", "About you", "What the AI has saved about you (USER.md)."),
    ("memory_plugin", "Memory plugin", "Instructions from an external memory such as Hindsight."),
    ("plugins", "Plugin instructions", "Text that enabled plugins add, such as Resourceful's rules."),
    ("session", "Chat details", "Hermes profile, date, time zone, model and provider."),
    ("runtime", "Computer and shell", "Operating system, folders and how to run commands."),
    ("other", "Everything else", "Your /personality or custom prompt, and text this list does not recognise."),
)
EXTRAS: tuple[tuple[str, str, str], ...] = (
    ("tools", "Tools", "Definitions of the terminal, files, web search and every other tool. Without them the AI can only "
                       "talk."),
    ("notes", "Notes added to your messages", "Recalled memories, plugin hints and Hermes notices placed after what you "
                                              "typed."),
)
SECTION_IDS = frozenset(item[0] for item in SECTIONS)
ALL_IDS = SECTION_IDS | {item[0] for item in EXTRAS}

# Hermes's own work, not a chat with the user: it needs its instructions and tools.
_BACKGROUND = frozenset({"cron", "subagent", "curator", "kanban", "background_review"})

# An OAuth sign-in with a Claude plan is refused without this first line, so it is always kept.
_CLAUDE_CODE_LINE = "You are Claude Code, Anthropic's official CLI for Claude."
_MINIMAL_INSTRUCTIONS = "You are a helpful assistant."  # the ChatGPT-plan endpoint refuses empty instructions

_lock = threading.RLock()


# ── Naming the parts of a system prompt ──────────────────────────────────────


def _hermes_texts(*names: str, module: str = "agent.prompt_builder") -> list[str]:
    """The current wording of these Hermes texts; names an other Hermes version lacks are skipped."""
    try:
        source = __import__(module, fromlist=["_"])
    except Exception:  # noqa: BLE001
        return []
    out = []
    for name in names:
        value = getattr(source, name, None)
        out += [v for v in (value.values() if isinstance(value, dict) else [value]) if isinstance(v, str) and v.strip()]
    return out


_starts_cache: Optional[tuple[tuple[int, str, tuple[str, ...]], ...]] = None


def _starts() -> tuple[tuple[int, str, tuple[str, ...]], ...]:
    """(stage, part, beginnings of its paragraphs). A stage never comes before an earlier one in the prompt."""
    global _starts_cache
    if _starts_cache is None:
        def heads(texts: Iterable[str], *fallback: str) -> tuple[str, ...]:
            return tuple(dict.fromkeys([t.strip().split("\n\n", 1)[0][:90] for t in texts] + list(fallback)))

        _starts_cache = (
            (1, "help", heads(_hermes_texts("HERMES_AGENT_HELP_GUIDANCE", "HERMES_AGENT_HELP_GUIDANCE_NO_SKILLS"),
                              "For help with Hermes Agent itself")),
            (2, "workflow", heads(
                _hermes_texts("TASK_COMPLETION_GUIDANCE", "PARALLEL_TOOL_CALL_GUIDANCE", "MEMORY_GUIDANCE",
                              "USER_PROFILE_GUIDANCE", "SESSION_SEARCH_GUIDANCE", "SKILLS_GUIDANCE", "KANBAN_GUIDANCE",
                              "CRON_PROACTIVE_GUIDANCE", "CRON_PROACTIVE_GUIDANCE_GRANTED", "STEER_CHANNEL_NOTE"),
                "# Finishing the job\n", "# Parallel tool calls\n", "You have persistent memory, carried across",
                "You have persistent user profile, carried across", "## Mid-turn user steering\n",
                "When the user references something from a past conversation", "# Kanban task execution protocol\n")),
            (2, "tool_rules", heads(
                _hermes_texts("TOOL_USE_ENFORCEMENT_GUIDANCE", "GOOGLE_MODEL_OPERATIONAL_GUIDANCE",
                              "OPENAI_MODEL_EXECUTION_GUIDANCE"),
                "# Tool-use enforcement\n", "# Execution discipline\n", "# Google model operational directives\n")),
            (2, "session", ("You are powered by the model named ",)),
            (2, "skills", ('[IMPORTANT: The "',)),
            (3, "coding", heads(_hermes_texts("CODING_AGENT_GUIDANCE", module="agent.coding_context"),
                                "You are a coding agent pairing with the user", "Operator instructions (from config):")),
            (3, "project", ("# Project Context",)),
            (3, "workspace", heads(_hermes_texts("WORKSPACE_BLOCK_HEADER", module="agent.coding_context"),
                                   "Workspace (snapshot at session start")),
            (3, "platform", heads(_hermes_texts("PLATFORM_HINTS", "DESKTOP_REPLY_HINT"),
                                  "Hermes app chat (", "You are chatting inside the Hermes desktop app",
                                  "Python toolchain: ", "## User's computer\n", "## Connected machines",
                                  "Delivery destination (", "## Messaging other agents")),
            (4, "skills", ("## Skills",)),
            (5, "memory", ("═" * 46 + "\nMEMORY (",)),
            (5, "user", ("═" * 46 + "\nUSER PROFILE (",)),
            (5, "memory_plugin", ("# Hindsight",)),
            (6, "plugins", ("<!-- hermes-plugin-sections:start -->",)),
            (7, "session", ("Active Hermes profile: ", "Conversation started: ", "Timezone: ")),
            (8, "runtime", ("# Hermes runtime environment",)),
        )
    return _starts_cache


# Parts made of single paragraphs: one that follows and is not recognised is somebody else's text.
_ONE_PARAGRAPH = frozenset({"help", "workflow", "session", "workspace"})
_ENDS = {"plugins": "<!-- hermes-plugin-sections:end -->", "runtime": "<!-- End Hermes runtime environment -->"}


def segment(prompt: str) -> list[tuple[str, str]]:
    """The prompt as (part, text) runs in order. Joined with blank lines they give the prompt back."""
    if not isinstance(prompt, str) or not prompt.strip():
        return []
    paragraphs = prompt.split("\n\n")
    starts = _starts()

    def begins(text: str, stage_wanted: int, part_wanted: str) -> bool:
        return any(text.startswith(head) for stage, part, heads in starts
                   if stage == stage_wanted and part == part_wanted for head in heads)

    # Free text comes before these two, and may quote them: the real one is the last one.
    help_at = next((i for i, p in enumerate(paragraphs) if begins(p, 1, "help")), -1)
    catalog = max((i for i, p in enumerate(paragraphs) if p.startswith("<available_skills>")), default=-1)
    skills_at = max((i for i, p in enumerate(paragraphs[:catalog + 1]) if p.startswith("## Skills")), default=-1)
    runtime_at = max((i for i, p in enumerate(paragraphs) if begins(p, 8, "runtime")), default=-1)

    runs: list[tuple[str, list[str]]] = []
    stage, part, closed = 0, "identity", False
    for i, text in enumerate(paragraphs):
        found = None
        if i == 0 and text.strip() == _CLAUDE_CODE_LINE:
            runs.append(("sign_in", [text]))
            continue
        end = _ENDS.get(part)
        enclosed = end is not None and not closed and any(end in later for later in paragraphs[i:])
        if not enclosed and (i >= help_at or help_at < 0):
            for at, name, heads in starts:
                if at < stage or not any(text.startswith(head) for head in heads):
                    continue
                if (at == 1 and i != help_at) or (at == 4 and i != skills_at) or (at == 8 and i != runtime_at):
                    continue
                if at == 3 and part == "project" and name in ("coding", "project"):
                    continue  # a project file quoting Hermes's own headings
                if name == "workspace" and "\n- Root: " not in text:
                    continue
                found = (at, name)
                break
        if found:
            stage, part, closed = found[0], found[1], False
        elif not enclosed and (part in _ONE_PARAGRAPH or closed):
            part, closed = "other", False
        elif part == "tool_rules" and not text.startswith("<"):
            part = "other"
        elif part in ("memory", "user") and re.match(r"# \S", text):
            part = "memory_plugin"
        if part in _ENDS and _ENDS[part] in text:
            closed = True
        if runs and runs[-1][0] == part:
            runs[-1][1].append(text)
        else:
            runs.append((part, [text]))
    return [(name, "\n\n".join(texts)) for name, texts in runs]


def filter_prompt(prompt: str, off: frozenset[str] | set[str]) -> str:
    """The prompt without the parts in ``off``; the very same string when nothing is taken out."""
    if not prompt or not off & SECTION_IDS:
        return prompt
    runs = segment(prompt)
    if off >= SECTION_IDS:
        kept = [text for part, text in runs if part == "sign_in"]
    else:
        kept = [text for part, text in runs if part not in off]
    return prompt if len(kept) == len(runs) else "\n\n".join(t for t in kept if t.strip())


def describe(prompt: str) -> list[dict[str, Any]]:
    """Every part with the text it has in this prompt, for the checklist."""
    texts: dict[str, list[str]] = {}
    for part, text in segment(prompt or ""):
        texts.setdefault("other" if part == "sign_in" else part, []).append(text)
    out = []
    for group, items in (("prompt", SECTIONS), ("extra", EXTRAS)):
        for part, label, about in items:
            text = "\n\n".join(texts.get(part, []))
            out.append({"id": part, "group": group, "label": label, "about": about, "text": text,
                        "tokens": (len(text) + 3) // 4})
    return out


# ── The saved choice ─────────────────────────────────────────────────────────
# {"version": 1, "all": rule, "chats": {<first id of the chat>: rule}}; rule = {"send": all|none|custom, "off": [...]}

SENDS = ("all", "none", "custom")
_MAX_CHATS = 1000
_settings_cache: dict[str, tuple[tuple[int, int], dict]] = {}


def _data_dir() -> Path:
    from plugins.plugin_storage import plugin_data_dir

    return plugin_data_dir(PLUGIN_NAME)


def _clean_rule(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    listed = raw.get("off")
    off = sorted({p for p in (listed if isinstance(listed, list) else []) if p in ALL_IDS})
    send = raw.get("send") if raw.get("send") in SENDS else "all"
    if send == "custom" and not off:
        send = "all"
    elif send == "custom" and len(off) == len(ALL_IDS):
        send, off = "none", []
    return {"send": send, "off": off}  # off is kept while everything or nothing is sent, to go back to


def load_settings() -> dict[str, Any]:
    empty = {"version": 1, "all": _clean_rule(None), "chats": {}}
    try:
        path = _data_dir() / "prompt_control.json"
        stat = path.stat()
    except OSError:
        return empty
    signature = (stat.st_mtime_ns, stat.st_size)
    with _lock:
        cached = _settings_cache.get(str(path))
        if cached is None or cached[0] != signature:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return empty
            raw = raw if isinstance(raw, dict) else {}
            chats = raw.get("chats") if isinstance(raw.get("chats"), dict) else {}
            cached = (signature, {"version": 1, "all": _clean_rule(raw.get("all")),
                                  "chats": {str(k): _clean_rule(v) for k, v in chats.items()}})
            _settings_cache[str(path)] = cached
        return copy.deepcopy(cached[1])


def save_rule(rule: Optional[dict[str, Any]], session_id: str = "") -> None:
    """Save the choice for one chat, or for all chats without a session. ``None`` removes a chat's own choice."""
    if rule is not None:
        unknown = [p for p in rule.get("off") or [] if p not in ALL_IDS]
        if unknown or rule.get("send") not in SENDS:
            raise ValueError(f"Unknown prompt part: {', '.join(map(str, unknown))}" if unknown
                             else "send must be all, none or custom")
    with _lock:
        data = load_settings()
        if not session_id:
            data["all"] = _clean_rule(rule)
        else:
            root = chat_root(session_id)
            data["chats"].pop(root, None)
            if rule is not None:
                data["chats"][root] = _clean_rule(rule)
                for old in list(data["chats"])[:-_MAX_CHATS]:
                    data["chats"].pop(old)
        path = _data_dir() / "prompt_control.json"
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(temporary, path)
        _settings_cache.pop(str(path), None)


_roots: OrderedDict[str, str] = OrderedDict()


def chat_root(session_id: str) -> str:
    """The chat's first id. Hermes continues a compressed chat under a new id; the choice must follow it."""
    session_id = (session_id or "").strip()
    with _lock:
        if session_id in _roots:
            return _roots[session_id]
    try:
        from persistence_assembly import open_persistence_reader, profile_scope, store_exists

        scope = profile_scope()
        if not store_exists(scope):
            return session_id
        with open_persistence_reader(scope.profile_dir) as store:
            resolved = store.sessions.resolve_id(session_id)
            if not resolved:
                return session_id  # not stored yet: ask again next time
            ids = store.lineage.lineage(store.lineage.tip(resolved))
            root = str(ids[0]) if ids else str(resolved)
    except Exception:  # noqa: BLE001 - a busy store: treat the id as it is, and ask again next time
        return session_id
    with _lock:
        _roots[session_id] = root
        while len(_roots) > 500:
            _roots.popitem(last=False)
    return root


def rule_for(session_id: str) -> tuple[bool, dict[str, Any]]:
    """(does this chat have a choice of its own, the choice that applies to it)."""
    data = load_settings()
    if session_id and data["chats"]:
        for key in (session_id, chat_root(session_id)):
            if key in data["chats"]:
                return True, data["chats"][key]
    return False, data["all"]


def parts_off(rule: dict[str, Any]) -> frozenset[str]:
    return {"all": frozenset(), "none": ALL_IDS}.get(rule["send"], frozenset(rule["off"]))


# ── Notes Hermes and plugins add after your text ─────────────────────────────
# Hermes sends "<your message>\n\n<notes>" as one string. At the start of each turn the message is still bare; its
# length and hash are kept (never its text), which later tells exactly where the notes begin.

_FENCE = re.compile(r"\n*<\s*memory-context\s*>[\s\S]*?</\s*memory-context\s*>", re.IGNORECASE)
_MAX_MARKS = 20000


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _first(text: str) -> str:
    return _hash(text.split("\n\n", 1)[0])


def _marks_db() -> sqlite3.Connection:
    db = sqlite3.connect(_data_dir() / "messages.db", timeout=3)
    db.execute("CREATE TABLE IF NOT EXISTS marks (hash TEXT PRIMARY KEY, first TEXT, length INTEGER, parted INTEGER, "
               "at REAL)")
    db.execute("CREATE INDEX IF NOT EXISTS marks_first ON marks (first)")
    return db


def remember_message(user_message: Any = None, conversation_history: Any = None, **_context: Any) -> None:
    """``pre_llm_call`` hook: runs before anything is added to the message."""
    try:
        content = next((m.get("content") for m in reversed(conversation_history or [])
                        if isinstance(m, dict) and m.get("role") == "user"), user_message)
        parted = isinstance(content, list)
        texts = [p.get("text") for p in content if isinstance(p, dict)] if parted else [content]
        rows = [(_hash(t), _first(t), len(t), int(parted), time.time()) for t in texts if isinstance(t, str) and t]
        if not rows:
            return
        db = _marks_db()
        try:
            with db:
                db.executemany("INSERT OR REPLACE INTO marks VALUES (?, ?, ?, ?, ?)", rows)
                db.execute("DELETE FROM marks WHERE at < (SELECT at FROM marks ORDER BY at DESC LIMIT 1 OFFSET ?)",
                           (_MAX_MARKS,))
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - only the removal of notes depends on it
        logger.debug("desktop-extras: could not note a message's length", exc_info=True)


class _OwnText:
    """Finds the user's own words in message texts, with one database connection for a request."""

    def __init__(self) -> None:
        self.db = _marks_db()

    def close(self) -> None:
        self.db.close()

    def cut(self, text: str) -> tuple[str, Optional[bool]]:
        """(the text without notes, was it a message with several parts; None when it is not a known message)."""
        rows = self.db.execute("SELECT length, hash, parted FROM marks WHERE first = ? AND length <= ? "
                               "ORDER BY length DESC", (_first(text), len(text)))
        for length, digest, parted in rows:
            if (length == len(text) or text.startswith("\n\n", length)) and _hash(text[:length]) == digest:
                return text[:length], bool(parted)
        return _FENCE.sub("", text), None  # a message from before this plugin: only the marked memory block


def _strip_notes(items: list[Any]) -> list[Any]:
    own = _OwnText()
    try:
        out = []
        for item in items:
            if isinstance(item, dict) and item.get("role") == "user":
                content = item.get("content")
                if isinstance(content, str):
                    item = {**item, "content": own.cut(content)[0]}
                elif isinstance(content, list):
                    parts, several = [], False
                    for part in content:
                        text = part.get("text") if isinstance(part, dict) else None
                        if not isinstance(text, str):
                            parts.append(part)
                            continue
                        cut, parted = own.cut(text)
                        if parted is None and (several or not cut.strip()):
                            continue  # after a message with pictures, the notes are a part of their own
                        several = several or bool(parted)
                        parts.append({**part, "text": cut})
                    item = {**item, "content": parts or content}
            out.append(item)
        return out
    finally:
        own.close()


# ── Rewriting a request ──────────────────────────────────────────────────────


def _text_of(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(t for t in (p if isinstance(p, str) else p.get("text") if isinstance(p, dict) else None
                                     for p in content) if isinstance(t, str))
    return content if isinstance(content, str) else "" if content is None else json.dumps(content, ensure_ascii=False)


def _join_blocks(texts: list[str]) -> str:
    out = ""
    for text in texts:
        out += text if not out or out.endswith("\n\n") or text.startswith("\n") else "\n\n" + text
    return out


def _filter_blocks(blocks: list[Any], off: frozenset[str]) -> list[Any]:
    """A system prompt sent as several text blocks (they mark what the provider caches)."""
    texts = [b for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)]
    kept_first = [b for b in texts[:1] if b["text"].strip() == _CLAUDE_CODE_LINE]
    rest = texts[len(kept_first):]
    before = _join_blocks([b["text"] for b in rest])
    after = filter_prompt(before, off)
    if after == before:
        return blocks
    out = list(kept_first)
    if after.strip():
        block = {**rest[0], "text": after}
        block.pop("cache_control", None)
        cached = next((b["cache_control"] for b in reversed(rest) if b.get("cache_control")), None)
        out.append({**block, "cache_control": cached} if cached else block)
        out += [b for b in blocks if isinstance(b, dict) and "cachePoint" in b][-1:]
    return out


def _filter_system(value: Any, off: frozenset[str]) -> Any:
    return _filter_blocks(value, off) if isinstance(value, list) else filter_prompt(value, off) \
        if isinstance(value, str) else value


def _call_text(name: Any, arguments: Any) -> str:
    arguments = arguments if isinstance(arguments, str) else json.dumps(arguments or {}, ensure_ascii=False)
    return f"[Used the tool {name or 'unknown'}: {arguments}]"


def _tools_as_text(messages: list[Any]) -> list[Any]:
    """Earlier tool calls and results as plain text: providers refuse them in a request that has no tools."""
    out: list[Any] = []

    def add(message: dict) -> None:
        last = out[-1] if out else None
        if message["role"] == "assistant" and isinstance(last, dict) and last.get("role") == "assistant" \
                and isinstance(last.get("content"), str) and isinstance(message.get("content"), str):
            joined = "\n\n".join(t for t in (last["content"], message["content"]) if t)
            out[-1] = {**last, **{k: v for k, v in message.items() if k not in last}, "content": joined}
        else:
            out.append(message)

    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        role, content = message.get("role"), message.get("content")
        if role == "tool":
            add({"role": "assistant", "content": f"[Tool result: {_text_of(content)}]"})
            continue
        if role == "assistant" and message.get("tool_calls"):
            calls = [_call_text((c.get("function") or {}).get("name"), (c.get("function") or {}).get("arguments"))
                     for c in message["tool_calls"] if isinstance(c, dict)]
            message = {k: v for k, v in message.items() if k != "tool_calls"}
            add({**message, "content": "\n".join(t for t in [_text_of(content), *calls] if t)})
            continue
        if isinstance(content, list):  # Anthropic and Bedrock keep calls and results inside the content
            changed, parts, results = False, [], 0
            for part in content:
                new = _tool_part_as_text(part)
                changed |= new is not part
                results += new is not part and role == "user"
                parts.append(new)
            if changed:
                only_results = role == "user" and results == len(content)
                message = {**message, "role": "assistant" if only_results else role, "content": parts}
        if role == "assistant":
            add(message)  # the answer after a tool call: one message, some models refuse two in a row
        else:
            out.append(message)
    return out


def _tool_part_as_text(part: Any) -> Any:
    if not isinstance(part, dict):
        return part
    if part.get("type") == "tool_use":
        return {"type": "text", "text": _call_text(part.get("name"), part.get("input"))}
    if part.get("type") == "tool_result":
        return {"type": "text", "text": f"[Tool result: {_text_of(part.get('content'))}]"}
    if "toolUse" in part:
        return {"text": _call_text((part["toolUse"] or {}).get("name"), (part["toolUse"] or {}).get("input"))}
    if "toolResult" in part:
        return {"text": f"[Tool result: {_text_of((part['toolResult'] or {}).get('content'))}]"}
    return part


def _responses_tools_as_text(items: list[Any]) -> list[Any]:
    """The same for the Responses API, where calls and results are items of their own."""
    out: list[Any] = []
    for item in items:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind in ("function_call", "custom_tool_call"):
            while out and isinstance(out[-1], dict) and out[-1].get("type") == "reasoning":
                out.pop()  # refused without the call it belongs to
            text = _call_text(item.get("name"), item.get("arguments") or item.get("input"))
        elif kind in ("function_call_output", "custom_tool_call_output"):
            text = f"[Tool result: {_text_of(item.get('output'))}]"
        else:
            out.append(item)
            continue
        out.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
    return out


def apply(request: dict[str, Any], off: frozenset[str], *, provider: str = "", base_url: str = "") -> dict[str, Any]:
    """A copy of the request without the parts in ``off``. The shape tells the API format apart."""
    out = dict(request)
    if off & SECTION_IDS:
        if "system" in out:  # Anthropic, Bedrock
            out["system"] = _filter_system(out["system"], off)
            if not out["system"]:
                out.pop("system")
        if "instructions" in out:  # Responses API
            kept = _filter_system(out["instructions"], off)
            chatgpt = provider == "openai-codex" or "chatgpt.com" in (base_url or "")
            if kept or chatgpt:
                out["instructions"] = kept or _MINIMAL_INSTRUCTIONS
            else:
                out.pop("instructions")
        for key in ("messages", "input"):
            if not isinstance(out.get(key), list):
                continue
            leading, kept = True, []
            for item in out[key]:
                leading = leading and isinstance(item, dict) and item.get("role") in ("system", "developer")
                if leading:  # later system messages are Hermes's own notices inside the chat
                    content = _filter_system(item.get("content"), off)
                    if not content:
                        continue
                    item = {**item, "content": content}
                kept.append(item)
            out[key] = kept
    if "tools" in off:
        for key in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call", "toolConfig"):
            out.pop(key, None)
        if isinstance(out.get("messages"), list):
            out["messages"] = _tools_as_text(out["messages"])
        if isinstance(out.get("input"), list):
            out["input"] = _responses_tools_as_text(out["input"])
    if "notes" in off:
        for key in ("messages", "input"):
            if isinstance(out.get(key), list):
                out[key] = _strip_notes(out[key])
    return out


_turns: OrderedDict[tuple[str, str], frozenset[str]] = OrderedDict()


def _off_for_turn(session_id: str, turn_id: str) -> frozenset[str]:
    """The choice as it was when the turn began: taking the tools away halfway would cut off work in progress."""
    key = (session_id, turn_id)
    with _lock:
        if turn_id and key in _turns:
            return _turns[key]
    off = parts_off(rule_for(session_id)[1])
    with _lock:
        if turn_id:
            _turns[key] = off
            while len(_turns) > 200:
                _turns.popitem(last=False)
    return off


def request_middleware(request: Any = None, **context: Any) -> Optional[dict[str, Any]]:
    """``llm_request`` middleware: every request of a chat passes here just before it is sent."""
    if not isinstance(request, dict):
        return None
    try:
        if str(context.get("platform") or "").lower() in _BACKGROUND or os.environ.get("HERMES_KANBAN_TASK"):
            return None
        off = _off_for_turn(str(context.get("session_id") or ""), str(context.get("turn_id") or ""))
        if not off:
            return None
        changed = apply(request, off, provider=str(context.get("provider") or ""),
                        base_url=str(context.get("base_url") or ""))
        return {"request": changed, "source": PLUGIN_NAME, "reason": "prompt control"}
    except Exception:  # noqa: BLE001 - a chat must go on; the log says the prompt was sent whole
        logger.warning("desktop-extras: prompt control failed, so this request was sent unchanged", exc_info=True)
        return None
