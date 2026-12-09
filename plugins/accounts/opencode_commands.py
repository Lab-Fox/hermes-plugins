"""Command handlers shared by ``hermes opencode`` (terminal) and ``/opencode`` (chat).

Same subcommands and output as the old opencode-accounts plugin; the account
now lives in the shared accounts store (section ``opencode``, used by both
opencode-zen and opencode-go), so ``/keys`` and the Desktop menu see it too.
No relative imports: this file must also load on its own.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

USAGE = "/opencode [use <label> | free]"
_APPLIES = ("It applies to both opencode-zen and opencode-go. New chats use it straight away, and so "
            "does the next message in a Desktop or messaging chat. A terminal chat that is already "
            "open keeps its current key until restarted.")
# The store ships with the model-provider half (Hermes loads that first, on its own path).
_PROVIDER_DIR = Path(__file__).resolve().parent.parent / "model-providers" / "accounts"


def _module(name: str):
    """A module of the model-provider half (one copy, one cache, whoever imports it first)."""
    module = sys.modules.get(name)
    if module is None:
        if str(_PROVIDER_DIR) not in sys.path:
            sys.path.insert(0, str(_PROVIDER_DIR))
        module = importlib.import_module(name)
    return module


def _accounts():
    """The OpenCode side of the shared store."""
    return _module("accounts_opencode")


def _free_client():
    """The free-model transport that ships with the model-provider half."""
    return _module("opencode_free")


def render_free() -> str:
    """The Zen free models the provider exposes right now. No account needed."""
    try:
        client_module = _free_client()
    except Exception as exc:  # noqa: BLE001 -- a listing command must not raise
        return f"The free-model transport is unavailable: {exc}"
    client = None
    try:
        client = client_module.OpenCodeClient()
        models = client.list_models(timeout=15.0)
    except Exception as exc:  # noqa: BLE001 -- a listing command must not raise
        return f"Could not list the OpenCode free models: {exc}"
    finally:
        if client is not None:
            client.close()
    if not models:
        return "OpenCode is not listing any free models right now."
    lines = ["OpenCode Zen free models (anonymous, no account needed):"]
    lines += [f"  {model}" for model in models]
    lines.append("")
    lines.append("Use one with: hermes model  (provider: opencode-free)")
    return "\n".join(lines)


def render_list() -> str:
    store = _accounts()
    adopted = store.adopt_existing_keys()
    rows = store.list_accounts()
    if not rows:
        return ("No OpenCode accounts saved yet. Create an API key at https://opencode.ai/console, "
                "then in a terminal run: hermes opencode add <label>\n"
                "(Free Zen models need no account: hermes opencode free)")
    lines = ["OpenCode accounts (* = active):"]
    lines += [f"  {'*' if r.active else ' '} {r.label:<14} {r.masked}" for r in rows]
    if store.usable_account() is None:
        lines.append("No account chosen: OpenCode requests stop until you pick one with: hermes opencode use <label>")
    if adopted:
        lines.append("Imported from .env: " + ", ".join(a.label for a in adopted)
                     + ". Rename with: hermes opencode rename <old> <new>")
    lines.append("Free Zen models need no account: hermes opencode free")
    return "\n".join(lines)


def use(label: str) -> str:
    store = _accounts()
    store.adopt_existing_keys()
    account = store.use_account(label)
    return f"OpenCode now uses '{account.label}' ({account.masked}). {_APPLIES}"


def slash(raw_args: str = "") -> str:
    store = _accounts()
    parts = (raw_args or "").split()
    try:
        if not parts or parts[0] in ("list", "ls"):
            return render_list()
        if parts[0] == "free":
            return render_free()
        if parts[0] == "use" and len(parts) == 2:
            return use(parts[1])
        if parts[0] in ("add", "remove", "rename"):
            # Keys must never be typed into a chat: the transcript would keep them.
            return f"Run that in a terminal instead: hermes opencode {parts[0]} ..."
    except store.AccountError as exc:
        return str(exc)
    return f"Usage: {USAGE}"


def setup_parser(parser) -> None:
    sub = parser.add_subparsers(dest="opencode_action")
    sub.add_parser("list", help="Show saved accounts and which one is active")
    add = sub.add_parser("add", help="Save an API key under a label (prompts for the key, hidden)")
    add.add_argument("label")
    add.add_argument("--api-key", dest="api_key", help="Pass the key instead of being prompted")
    use_p = sub.add_parser("use", help="Make a saved account the active one")
    use_p.add_argument("label")
    rename = sub.add_parser("rename", help="Rename a saved account")
    rename.add_argument("old")
    rename.add_argument("new")
    remove = sub.add_parser("remove", help="Forget a saved account")
    remove.add_argument("label")
    sub.add_parser("free", help="List the OpenCode Zen free models (no account needed)")


def handle(args) -> int:
    store = _accounts()
    action = getattr(args, "opencode_action", None) or "list"
    try:
        if action == "list":
            print(render_list())
        elif action == "free":
            print(render_free())
        elif action == "add":
            import getpass

            store.adopt_existing_keys()
            key = args.api_key or getpass.getpass("OpenCode API key (hidden): ")
            account = store.add_account(args.label, key)
            print(f"Saved '{account.label}'.")
            print(render_list())
        elif action == "use":
            print(use(args.label))
        elif action == "rename":
            store.adopt_existing_keys()
            print(f"Renamed to '{store.rename_account(args.old, args.new).label}'.")
        elif action == "remove":
            store.adopt_existing_keys()
            print(f"Removed '{store.remove_account(args.label).label}'.")
            print(render_list())
    except store.AccountError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
