"""`hermes publish-guard ...`: scan a repository by hand, and allow or forget findings.

`allow` and a full `scan` are the user's tools: the plugin's hook refuses to let the agent run them or
touch their files. A complete, clean `scan` records the exact repository state, so a push too large for
the in-chat check can go ahead (for 7 days, or until any commit changes).
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from hermes_sdk import CliArgument, CliContext, CliResult, CommandContext, Plugin
from hermes_sdk.commands import CliValue

from . import allowlist, gitscan
from . import guard_core as core
from . import profile as profiles

commands_plugin = Plugin()


def _redactor(ctx: CliContext):
    def redact(text: str, code_file: bool = False) -> str:
        try:
            return ctx.services.redaction.redact(text)
        except Exception:  # noqa: BLE001
            return text
    return redact


@commands_plugin.command(
    "publish-guard",
    description="Show Publish Guard protection status or allowed finding ids (read-only)",
    args_hint="[status|list]",
    argument_mode="options",
)
def cmd_publish_guard(ctx: CommandContext, raw_args: str) -> str:
    profiles.bind_services(ctx.services)
    sub = (raw_args or "").strip().lower() or "status"
    if sub == "list":
        allowed = allowlist.load()
        if not allowed:
            return "Publish Guard: no findings are allowed."
        lines = [f"Publish Guard allowed findings ({len(allowed)}):"]
        for fid, info in sorted(allowed.items()):
            lines.append(f"  {fid}  {info.get('added', '')}  {info.get('note', '')}".rstrip())
        return "\n".join(lines)
    if sub == "status":
        prof = profiles.cached_profile()
        allowed = allowlist.load()
        return (
            f"Publish Guard v1.4.0 (active)\n"
            f"  Watching:      {len(prof.secret_values)} .env/env secret(s), {len(prof.emails)} email(s), "
            f"{len(prof.labels)} key label(s), {len(prof.hostnames)} hostname(s)\n"
            f"  Ignored paths: {len(prof.ignore_paths)} glob(s) (real .env secrets always stay blocked)\n"
            f"  Allowlisted:   {len(allowed)} finding(s)\n"
            f"  Note: allowing/forgetting findings can only be done in your terminal via `hermes publish-guard allow <id>`."
        )
    return "Usage: /publish-guard [status|list]"


@commands_plugin.cli_command(
    "publish-guard scan",
    description="Scan what a push would send (default: current folder, whole history)",
    arguments=(
        CliArgument("path", optional=True, default=".", help="Repository or folder path (default .)"),
        CliArgument("--remote", default="", help="Only check commits this remote lacks (quicker; not recorded as verified)"),
        CliArgument("--files", flag=True, help="Scan files in the folder instead of git history"),
        CliArgument("--staged", flag=True, help="Scan only staged git changes (fast pre-commit check)"),
    ),
)
def cli_scan(ctx: CliContext, args: Mapping[str, CliValue]) -> str | CliResult:
    profiles.bind_services(ctx.services)
    folder = str(Path(str(args.get("path") or ".")).resolve())
    remote = str(args.get("remote") or "")
    scan_files_flag = bool(args.get("files"))
    staged_flag = bool(args.get("staged"))
    redact = _redactor(ctx)
    deadline = gitscan.Deadline(600)
    root = None

    if scan_files_flag:
        prof = profiles.build_profile(gitscan.repo_root(folder))
        files, how = gitscan.package_files(folder, "", deadline)
        result = gitscan.scan_files(files, folder, prof, redact, deadline, label=f"{len(files)} file(s): {how}")
    elif staged_flag:
        root = gitscan.repo_root(folder)
        if not root:
            return CliResult(f"{folder} is not inside a git repository.", 1)
        prof = profiles.build_profile(root)
        result = gitscan.scan_staged(root, prof, redact, deadline)
    else:
        root = gitscan.repo_root(folder)
        if not root:
            return CliResult(
                f"{folder} is not inside a git repository. Use --files to scan the folder's files.",
                1,
            )
        prof = profiles.build_profile(root)
        whole = not remote
        push = core.PublishAction(
            "git-push" if remote else "gh-visibility",
            "git push",
            root,
            pushes_history=True,
            remote=remote,
            full_history=whole,
            with_tags=True,
        )
        result = gitscan.scan_history(root, push, prof, redact, deadline)

    if result.error:
        return CliResult(f"Could not scan: {result.error}", 1)

    allowed = allowlist.load()
    findings = {f.id: f for f in result.findings}
    lines = [
        f"Scanned {result.scanned}." + (f" Incomplete: {result.incomplete}." if result.incomplete else "")
    ]
    for f in findings.values():
        tag = "allowed" if f.id in allowed else f.level
        lines.append(f"  [{f.id}] {tag:<7} {f.where} — {f.detail}" + (f": {f.excerpt}" if f.excerpt else ""))

    blocking = [f for f in findings.values() if f.level == core.BLOCK and f.id not in allowed]
    if blocking:
        lines.append(f"{len(blocking)} finding(s) would block a push.")
        return CliResult("\n".join(lines), 1)
    if result.incomplete:
        lines.append("The scan did not finish, so nothing was recorded.")
        return CliResult("\n".join(lines), 1)
    if root and not remote and not staged_flag and result.state_key and ctx.interactive:
        allowlist.verify(result.state_key)
        lines.append("Nothing private found. Recorded as verified: a push of exactly this state can go ahead.")
    else:
        lines.append("Nothing private found.")
    return "\n".join(lines)


@commands_plugin.cli_command(
    "publish-guard allow",
    description="Allow one finding by its id (it will no longer block)",
    arguments=(
        CliArgument("finding_id", help="Finding id to allow"),
        CliArgument("--reason", default="", help="Optional note explaining why it is safe"),
    ),
)
def cli_allow(ctx: CliContext, args: Mapping[str, CliValue]) -> str | CliResult:
    profiles.bind_services(ctx.services)
    finding_id = str(args.get("finding_id") or "").strip().lower()
    reason = str(args.get("reason") or "")
    if not ctx.interactive or ctx.ui is None:
        return CliResult("Run this in your own terminal: it needs your confirmation.", 1)
    if not ctx.ui.confirm(f"Allow finding {finding_id} to be published from now on?", default=False):
        return CliResult("Nothing changed.", 1)
    allowlist.allow(finding_id, reason)
    return f"Allowed {finding_id}. Every other finding still blocks."


@commands_plugin.cli_command(
    "publish-guard list",
    description="Show allowed findings",
)
def cli_list(ctx: CliContext, args: Mapping[str, CliValue]) -> str:
    profiles.bind_services(ctx.services)
    data = allowlist.load()
    if not data:
        return "No findings are allowed. Everything publish-guard finds will block."
    return "\n".join(
        f"  {fid}  allowed {info.get('allowed_at', '?')}  {info.get('reason', '')}"
        for fid, info in sorted(data.items())
    )


@commands_plugin.cli_command(
    "publish-guard forget",
    description="Stop allowing a finding (or --all)",
    arguments=(
        CliArgument("finding_id", optional=True, default="", help="Finding id to remove"),
        CliArgument("--all", flag=True, help="Clear every allowed finding"),
    ),
)
def cli_forget(ctx: CliContext, args: Mapping[str, CliValue]) -> str | CliResult:
    profiles.bind_services(ctx.services)
    fid = str(args.get("finding_id") or "").strip().lower()
    clear_all = bool(args.get("all"))
    if not fid and not clear_all:
        return CliResult("Give a finding id, or --all.", 1)
    count = allowlist.forget(None if clear_all else fid)
    return f"Stopped allowing {count} finding(s)."
