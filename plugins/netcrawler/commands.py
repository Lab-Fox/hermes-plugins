"""Slash command, CLI subcommands, and idle maintenance task for NetCrawler."""

from __future__ import annotations

import logging
from typing import Mapping

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    CommandContext,
    Plugin,
    Services,
)
from hermes_sdk.commands import CliValue
from hermes_sdk.services import IdleTaskRun

from .core import browser as browser_rung
from .core import jobs as crawl_jobs
from .core import pack as pack_mod
from .core.extract import extract_document
from .core.filters import compact
from .core.urlutil import normalize
from .runtime import runtime_for

logger = logging.getLogger("netcrawler.commands")

commands_plugin = Plugin()


def _format_bytes(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{int(size)} B"


def _status_lines(services: Services) -> list[str]:
    rt = runtime_for(services)
    settings = rt.settings()
    stats = rt.corpus().stats()
    live_jobs = crawl_jobs.list_jobs()
    running = [j for j in live_jobs if j.status in ("pending", "running")]
    pack_ok, pack_msg = pack_mod.available(settings.pack_home)
    browser_ok = browser_rung.available()

    lines = [
        f"NetCrawler v2.2.0 (profile: {services.profile})",
        f"  Data dir:   {settings.data_dir}",
        f"  Corpus:     {stats['documents']} docs, {stats['words']:,} words, {stats['sites']} sites ({_format_bytes(stats['db_bytes'])})",
        f"  Browser:    {'ready' if browser_ok else 'missing patchright/playwright'} (channel={settings.browser_channel}, headless={settings.headless})",
        f"  Pack:       {'ready (' + pack_mod.pack_home(settings.pack_home) + ')' if pack_ok else 'unavailable — ' + pack_msg}",
        f"  Crawl jobs: {len(running)} running / {len(live_jobs)} in memory",
        f"  Defaults:   max_pages={settings.max_pages}, max_depth={settings.max_depth}, concurrency={settings.concurrency}, robots={settings.respect_robots}",
    ]
    return lines


# --------------------------------------------------------------- slash command
@commands_plugin.command(
    "netcrawler",
    description="Show NetCrawler status, search the local corpus, list sites/jobs, or prune",
    args_hint="[status|search <query>|sites|jobs|prune]",
    argument_mode="options",
)
def cmd_netcrawler(ctx: CommandContext, raw_args: str) -> str:
    tokens = (raw_args or "").strip().split()
    sub = tokens[0].lower() if tokens else "status"
    rt = runtime_for(ctx.services)

    if sub in ("status", "info", "stats"):
        return "\n".join(_status_lines(ctx.services))

    if sub == "search":
        query = " ".join(tokens[1:]).strip()
        if not query:
            return "Usage: /netcrawler search <query>"
        rows = rt.corpus().search(query, limit=8)
        if not rows:
            return f"No local corpus matches for {query!r}."
        out = [f"Local corpus hits for {query!r} ({len(rows)}):"]
        for r in rows:
            out.append(f"- [{r['id']}] {r.get('title') or r['url']}\n  {r['url']}\n  {r.get('snippet') or ''}")
        return "\n".join(out)

    if sub == "sites":
        sites = rt.corpus().list_sites()[:20]
        if not sites:
            return "NetCrawler corpus has no crawled sites yet."
        rows = [f"- {s['host']}: {s['docs']} docs (last fetch: {s.get('last_fetch') or s.get('last_seen')})" for s in sites]
        return "Crawled sites (top 20):\n" + "\n".join(rows)

    if sub == "jobs":
        live = [j.status_dict() for j in crawl_jobs.list_jobs()]
        items = live or rt.corpus().list_runs(limit=10)
        if not items:
            return "No crawl jobs recorded."
        rows = []
        for item in items[:15]:
            jid = item.get("job_id") or item.get("id")
            status = item.get("status")
            seed = item.get("seed")
            pages = item.get("pages", (item.get("counts") or {}).get("pages", 0))
            rows.append(f"- {jid} [{status}] {pages} pages — {seed}")
        return "Crawl jobs:\n" + "\n".join(rows)

    if sub == "prune":
        cap = rt.settings().corpus_max_docs
        if len(tokens) > 1 and tokens[1].isdigit():
            cap = int(tokens[1])
        removed = rt.corpus().prune(cap)
        rt.corpus().optimize()
        return f"Pruned {removed} document(s) (cap={cap})."

    return "Usage: /netcrawler [status|sites|jobs|prune [max_docs]]"


# ---------------------------------------------------------------- CLI commands
@commands_plugin.cli_command(
    "netcrawler status",
    description="Show NetCrawler corpus, browser, and pack status",
)
def cli_netcrawler_status(ctx: CliContext, args: Mapping[str, CliValue]) -> str:
    return "\n".join(_status_lines(ctx.services))


@commands_plugin.cli_command(
    "netcrawler search",
    description="Run a keyless federated web search",
    arguments=(
        CliArgument("query", help="Search query"),
        CliArgument("--limit", kind=int, default=8, help="Max results (default 8)"),
        CliArgument(
            "--vertical",
            choices=("web", "news", "reference", "code", "papers", "discussions"),
            default="web",
            help="Search vertical",
        ),
    ),
)
def cli_netcrawler_search(ctx: CliContext, args: Mapping[str, CliValue]) -> str | CliResult:
    rt = runtime_for(ctx.services)
    query = str(args.get("query") or "").strip()
    limit = max(1, min(int(args.get("limit") or 8), 30))
    vertical = str(args.get("vertical") or "web")
    merged = rt.federation().search(query, limit=limit, vertical=vertical)
    rows = merged.get("results") or []
    if not rows:
        return CliResult(f"No results for {query!r} (engines: {merged.get('engines')})", 1)
    out = []
    for idx, item in enumerate(rows, 1):
        out.append(f"{idx}. {item.get('title') or item.get('url')}\n   {item.get('url')}")
        if item.get("snippet"):
            out.append(f"   {item['snippet'][:220]}")
    return "\n".join(out)


@commands_plugin.cli_command(
    "netcrawler fetch",
    description="Fetch one URL down the HTTP -> stealth browser ladder",
    arguments=(
        CliArgument("url", help="Absolute http(s) URL"),
        CliArgument("--mode", choices=("auto", "http", "browser"), default="auto", help="Fetch mode"),
        CliArgument("--max-chars", kind=int, default=8000, help="Max output characters"),
    ),
)
def cli_netcrawler_fetch(ctx: CliContext, args: Mapping[str, CliValue]) -> str | CliResult:
    rt = runtime_for(ctx.services)
    url = normalize(str(args.get("url") or ""))
    if not url:
        return CliResult("Invalid http(s) URL.", 2)
    if denied := rt.check_url(url):
        return CliResult(denied, 2)
    mode = str(args.get("mode") or "auto")
    max_chars = max(200, int(args.get("max_chars") or 8000))
    with rt.ladder() as ladder:
        res = ladder.fetch(url, mode=mode, allow_browser=(mode != "http"), try_api=True)
    if not res.ok:
        return CliResult(rt.safe_error(res.error or res.blocked or "fetch failed", url), 1)
    doc = extract_document(res)
    rt.corpus().upsert_doc(doc)
    header = f"# {doc.get('title') or doc.get('final_url')}\nURL: {doc.get('final_url')} ({doc.get('method')}, {doc.get('words')} words)\n\n"
    return header + compact(doc.get("markdown") or doc.get("text") or "", max_chars)


@commands_plugin.cli_command(
    "netcrawler corpus",
    description="Search or list sites in the local NetCrawler corpus",
    arguments=(
        CliArgument("query", optional=True, default="", help="Optional full-text query"),
        CliArgument("--site", default="", help="Filter by host substring"),
        CliArgument("--limit", kind=int, default=10, help="Max rows"),
    ),
)
def cli_netcrawler_corpus(ctx: CliContext, args: Mapping[str, CliValue]) -> str:
    rt = runtime_for(ctx.services)
    query = str(args.get("query") or "").strip()
    site = str(args.get("site") or "").strip()
    limit = max(1, min(int(args.get("limit") or 10), 100))
    if not query:
        sites = rt.corpus().list_sites()[:limit]
        if not sites:
            return "Corpus is empty."
        return "\n".join(f"{s['docs']:>5}  {s['host']}" for s in sites)
    rows = rt.corpus().search(query, site=site, limit=limit)
    if not rows:
        return f"No corpus hits for {query!r}."
    return "\n".join(
        f"[{r['id']}] {r.get('title') or r['url']}\n     {r['url']}\n     {r.get('snippet') or ''}"
        for r in rows
    )


@commands_plugin.cli_command(
    "netcrawler prune",
    description="Prune oldest corpus documents down to the configured cap",
    arguments=(
        CliArgument("--max-docs", kind=int, default=0, help="Override corpus_max_docs cap"),
    ),
)
def cli_netcrawler_prune(ctx: CliContext, args: Mapping[str, CliValue]) -> str:
    rt = runtime_for(ctx.services)
    override = int(args.get("max_docs") or 0)
    cap = override if override > 0 else rt.settings().corpus_max_docs
    removed = rt.corpus().prune(cap)
    rt.corpus().optimize()
    return f"Pruned {removed} document(s) (cap={cap})."


# ------------------------------------------------------------------- idle task
@commands_plugin.idle_task(
    "corpus-maintenance",
    interval_hours=24.0,
    min_idle_hours=2.0,
)
def idle_corpus_maintenance(services: Services, run: IdleTaskRun) -> str | None:
    rt = runtime_for(services)
    cap = rt.settings().corpus_max_docs
    corp = rt.corpus()
    removed = corp.prune(cap)
    corp.optimize()
    if removed:
        return f"Pruned {removed} oldest documents (cap={cap}) and optimized corpus.db"
    return None
