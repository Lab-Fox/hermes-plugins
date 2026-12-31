"""NetCrawler SDK tools — typed inputs, host policy checks, and clean JSON outputs.

All 11 tools keep their established names and ``toolset="netcrawler"`` so saved
Hermes toolset selections continue working without change. Every handler returns
a JSON string with ``{"ok": bool, ...}`` and never raises uncaught exceptions.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from hermes_sdk import Plugin, ToolCall, ToolParams

from .core import api as api_mod
from .core import jobs as crawl_jobs
from .core import pack as pack_mod
from .core import probe as probe_mod
from .core.config import Settings
from .core.extract import extract_document
from .core.filters import compact, prune_to_markdown
from .core.httpfetch import FetchResult, HttpClient
from .core.search import Hit, hits_from_web_search
from .core.selectors import extract_records, records_to_csv
from .core.urlutil import host_of, normalize
from .runtime import (
    NetCrawlerRuntime,
    in_web_search_dispatch,
    runtime_for,
    set_web_search_dispatch,
)

logger = logging.getLogger("netcrawler.tools")

tools_plugin = Plugin()


# --------------------------------------------------------------------- helpers
def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _ok(**payload: Any) -> str:
    return _json({"ok": True, **payload})


def _err(code: str, message: str, **payload: Any) -> str:
    return _json({"ok": False, "error": {"code": code, "message": message}, **payload})


def _int_arg(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _dispatch_web_search(ctx: ToolCall, query: str, limit: int) -> list[Hit]:
    """Ask Hermes' configured web_search tool for one more voter (never recursing)."""
    if in_web_search_dispatch():
        return []
    try:
        configured = (
            ctx.services.host_settings.get("web.search_backend")
            or ctx.services.host_settings.get("web.backend")
            or ""
        )
        if str(configured).strip().lower() == "netcrawler":
            return []
    except Exception:
        pass

    set_web_search_dispatch(True)
    try:
        result = ctx.services.tools.call(
            "web_search", {"query": query, "limit": max(1, min(limit, 20))}
        )
    except Exception as exc:
        logger.debug("web_search dispatch failed: %s", exc)
        return []
    finally:
        set_web_search_dispatch(False)

    hits = hits_from_web_search(result)
    if not hits and isinstance(result, str):
        try:
            wrapper = json.loads(result)
            if isinstance(wrapper, dict) and "content" in wrapper:
                hits = hits_from_web_search(wrapper["content"])
        except (json.JSONDecodeError, TypeError):
            pass
    return hits


def _maybe_prune(rt: NetCrawlerRuntime, settings: Settings) -> None:
    """Keep the corpus under ``corpus_max_docs`` after single-page writes."""
    try:
        corp = rt.corpus()
        if corp.stats()["documents"] > settings.corpus_max_docs:
            corp.prune(settings.corpus_max_docs)
    except Exception:
        pass


# ------------------------------------------------------------------ param types
class _PermissiveParams(ToolParams, extra="ignore"):
    """Preserve backwards-compatible extra-key tolerance while validating known fields."""


class NetSearchParams(_PermissiveParams):
    query: str = Field(..., description="Search query.")
    limit: int = Field(8, ge=1, le=30, description="Number of ranked results (default 8, max 30).")
    fetch: bool = Field(
        True,
        description="Fetch and extract the top results (default true). Set false for links only.",
    )
    read_count: int = Field(
        3, ge=0, le=8, description="How many of the top results to actually fetch (default 3, max 8)."
    )
    vertical: Literal["web", "news", "reference", "code", "papers", "discussions"] = Field(
        "web",
        description="Restrict or extend the source set: news, Wikipedia, Stack Overflow, arXiv, Reddit/HN.",
    )
    engines: list[str] | None = Field(
        None,
        description="Optional engine allow-list, e.g. ['ddg-html', 'bing-rss']. Omit for all.",
    )
    site: str = Field(
        "",
        description="Restrict results to a domain (appended as a site: operator and post-filtered).",
    )
    use_hermes_search: bool = Field(
        True,
        description="Also include the configured Hermes web_search provider as a voter (default true).",
    )
    max_chars: int = Field(
        4000, ge=200, le=60000, description="Cap for each fetched page's returned text (default 4000)."
    )


class NetFetchParams(_PermissiveParams):
    url: str = Field("", description="Absolute http(s) URL (omit when using batch `urls`).")
    urls: list[str] | None = Field(
        None,
        description="Optional batch of up to 10 http(s) URLs to fetch in parallel in one tool call.",
    )
    mode: Literal["auto", "http", "browser"] = Field(
        "auto", description="Fetch strategy (default auto)."
    )
    headless: bool | None = Field(
        None, description="Run the browser headless (default uses plugin setting, usually true)."
    )
    save: bool = Field(True, description="Store the document in the local corpus (default true).")
    query: str = Field(
        "", description="Optional focus query: also returns a pruned 'fit_markdown'."
    )
    max_chars: int = Field(
        12000, ge=200, le=100000, description="Cap for returned markdown (default 12000)."
    )


class NetCrawlParams(_PermissiveParams):
    url: str = Field("", description="Seed URL (site root or a section; optional when resume_job_id is set).")
    resume_job_id: str = Field(
        "",
        description="Optional previous job_id to resume from its persisted SQLite frontier.",
    )
    max_pages: int | None = Field(
        None, ge=1, le=2000, description="Page cap (default from settings, usually 40, max 2000)."
    )
    max_depth: int | None = Field(
        None, ge=0, le=8, description="Link depth (default from settings, usually 2, max 8)."
    )
    strategy: Literal["bfs", "dfs", "best-first"] = Field(
        "bfs", description="Traversal order (default bfs)."
    )
    query: str = Field(
        "",
        description="What you are looking for — drives best-first ranking, fit_markdown and adaptive stopping.",
    )
    include: str = Field("", description="Regex: only URLs matching this.")
    exclude: str = Field("", description="Regex: skip URLs matching this.")
    use_sitemap: bool = Field(True, description="Seed from sitemaps (default true).")
    respect_robots: bool | None = Field(
        None, description="Obey robots.txt (default from settings, usually true)."
    )
    allow_browser: bool = Field(
        True, description="Allow browser escalation during the crawl (default true)."
    )
    allow_subdomains: bool = Field(
        True, description="Stay within the registrable domain (default true)."
    )
    concurrency: int | None = Field(
        None, ge=1, le=8, description="Parallel fetches (default from settings, usually 4, max 8)."
    )
    deadline_s: int = Field(
        600, ge=30, le=7200, description="Wall-clock budget for the whole crawl (default 600)."
    )
    adaptive: bool = Field(
        True, description="Stop early when pages stop adding new relevant terms (default true)."
    )
    refresh: bool = Field(
        False, description="Re-fetch pages even if they are already stored in the corpus (default false)."
    )
    wait_s: int = Field(
        0, ge=0, le=600, description="If >0, block up to this many seconds and return the final summary."
    )


class NetStatusParams(_PermissiveParams):
    job_id: str = Field("", description="Job id from net_crawl.")
    action: Literal["status", "list", "cancel"] = Field(
        "status", description="What to do (default status)."
    )


class NetExtractParams(_PermissiveParams):
    url: str = Field("", description="Page URL (reuses recent HTML cache unless refresh=true).")
    doc_id: int | None = Field(None, description="Alternatively: a corpus document id.")
    html: str = Field("", description="Alternatively: raw HTML string to extract from directly.")
    spec: dict[str, Any] = Field(
        ...,
        description=(
            "Extraction spec: {item: 'css selector', fields: {name: 'sel' | "
            "{selector|css|xpath, attr, all}}, limit: n}"
        ),
    )
    format: Literal["json", "csv"] = Field("json", description="Output format (default json).")
    refresh: bool = Field(False, description="Re-fetch even if the URL's HTML is cached.")
    resolve_urls: bool = Field(
        False, description="Absolutize extracted href/src attributes against the page URL."
    )


class NetCorpusParams(_PermissiveParams):
    action: Literal["search", "get", "sites", "stats", "export", "delete", "prune", "links"] = Field(
        "search", description="Operation (default search)."
    )
    query: str = Field("", description="Full-text query for action=search.")
    site: str = Field("", description="Restrict to a host substring (search/export/delete).")
    limit: int = Field(10, ge=1, le=200, description="Max rows (default 10) or max_docs for prune.")
    doc_id: int | None = Field(None, description="Document id for action=get, delete, or links.")
    url: str = Field("", description="URL for action=get, delete, or links.")
    direction: Literal["both", "out", "in"] = Field(
        "both", description="For action=links: out (outlinks), in (backlinks), or both (default)."
    )
    path: str = Field("", description="Output directory for action=export.")
    max_docs: int | None = Field(
        None, ge=0, description="Optional target cap for action=prune (defaults to corpus_max_docs)."
    )


class NetApiParams(_PermissiveParams):
    url: str = Field(..., description="Site root, any page on the site, or a JSON endpoint.")
    endpoint: str = Field("", description="Explicit API collection URL; skips discovery.")
    kind: Literal["auto", "wp", "json", "feed"] = Field(
        "auto", description="Dialect hint: auto, wp, json, or feed (RSS/Atom) (default auto)."
    )
    items_path: str = Field(
        "",
        description="Dotted path to the record list, e.g. 'data.items'. Auto-detected by default.",
    )
    fields: dict[str, str] | None = Field(
        None,
        description=(
            "Field map {name: dotted.path}. Defaults to the WordPress set "
            "(title, url, date, excerpt) or every scalar on the first record."
        ),
    )
    per_page: int = Field(
        100, ge=1, le=100, description="Records per request on page-style APIs (default 100, max 100)."
    )
    max_pages: int = Field(5, ge=1, le=50, description="Page cap (default 5, max 50).")
    max_items: int = Field(200, ge=1, le=5000, description="Record cap (default 200, max 5000).")
    store: bool = Field(True, description="Store each record in the corpus (default true).")


class NetBrowseParams(_PermissiveParams):
    url: str = Field(..., description="Page to render.")
    session: str = Field(
        "", description="Session id from net_session to render as that identity."
    )
    query: str = Field("", description="Focus the extracted markdown on this query.")
    save: bool = Field(True, description="Store the page in the corpus (default true).")
    headless: bool = Field(True, description="Headless render (default true).")
    max_flows: int = Field(
        120, ge=5, le=800, description="How many network requests to list (default 120)."
    )
    max_chars: int = Field(
        12000, ge=500, le=60000, description="Cap for returned markdown (default 12000)."
    )
    timeout_s: float = Field(
        90.0, ge=5.0, le=300.0, description="Hard deadline for the render (default 90)."
    )


class NetSessionParams(_PermissiveParams):
    action: Literal["list", "capture", "show", "fork", "lineage"] = Field(
        "list",
        description="Operation (default list). lineage shows where a session came from and what it produced.",
    )
    url: str = Field("", description="Page for action=capture, or page to open for action=fork.")
    id: str = Field("", description="Session id (first 12 chars is enough) for show/fork/lineage.")
    label: str = Field("", description="Label for action=capture.")
    wait_s: float = Field(
        3.0, ge=0.0, le=60.0, description="Settle time before capturing (default 3)."
    )


class NetReplayParams(_PermissiveParams):
    action: Literal["send", "diff"] = Field("send", description="Operation (default send).")
    capture_id: int | None = Field(None, description="Capture to seed the request from.")
    flow: int = Field(0, ge=0, description="Index within that capture (default 0).")
    url: str = Field("", description="Request url when not seeding from a capture.")
    method: str = Field("GET", description="HTTP method (default GET).")
    headers: list[list[str]] | None = Field(
        None, description="Ordered [name, value] pairs for a manual request. Order is preserved."
    )
    body: str | None = Field(None, description="Request body for a manual request.")
    set_headers: list[str] | None = Field(
        None, description="Headers to add or replace, e.g. ['Referer: https://x/']."
    )
    drop_headers: list[str] | None = Field(None, description="Headers to remove.")
    header_order: str | None = Field(
        None, description="Comma-separated header names to move to the front, in that order."
    )
    body_replace: list[str] | None = Field(
        None, description="[old, new] substring replacement inside the body."
    )
    change_method: str | None = Field(None, description="Mutate the method.")
    change_url: str | None = Field(None, description="Mutate the url.")
    change_body: str | None = Field(None, description="Replace the whole body.")
    label: str = Field("", description="Label for this replay.")
    a: int | None = Field(None, description="First replay id for action=diff.")
    b: int | None = Field(None, description="Second replay id for action=diff.")
    timeout_s: float = Field(30.0, ge=1.0, le=180.0, description="Request timeout (default 30).")


class NetProbeParams(_PermissiveParams):
    mode: Literal["matrix", "endpoints", "jwt"] = Field(
        ...,
        description="matrix = URL variant table; endpoints = JS bundle harvest; jwt = decode/crack.",
    )
    url: str = Field(
        "", description="matrix: base URL (a file URL's directory is used). endpoints: page URL."
    )
    paths: list[str] | None = Field(
        None, description="matrix: relative paths or absolute URLs to test against the base."
    )
    template: str = Field(
        "", description="matrix: full URL with {value} placeholder, expanded once per value."
    )
    values: list[str] | None = Field(None, description="matrix: values substituted into template.")
    headers: list[str] | None = Field(
        None, description="Headers as 'Name: value' strings, applied to every request."
    )
    referer: str = Field("", description="Referer to send (some CDNs gate on it).")
    range_bytes: int = Field(
        1024,
        ge=0,
        le=65536,
        description="Bytes requested per variant (default 1024). 0 sends no Range header.",
    )
    method: Literal["GET", "HEAD"] = Field(
        "GET", description="matrix: HTTP verb (default GET; use HEAD for header-only checks)."
    )
    follow: bool = Field(True, description="Follow redirects (default true).")
    max_scripts: int = Field(
        25, ge=1, le=60, description="endpoints: bundle cap (default 25)."
    )
    token: str = Field("", description="jwt: the token to inspect.")
    wordlist: list[str] | None = Field(
        None, description="jwt: candidate HS256 secrets to test."
    )


# ------------------------------------------------------------------- net_fetch
def _diff_summary(old_text: str, new_text: str, max_chars: int = 1500) -> dict[str, Any]:
    old_lines = (old_text or "").splitlines()
    new_lines = (new_text or "").splitlines()
    diff_lines = list(difflib.unified_diff(old_lines, new_lines, fromfile="previous", tofile="current", n=1, lineterm=""))
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    preview = "\n".join(diff_lines)
    if len(preview) > max_chars:
        preview = preview[:max_chars] + "\n... [diff truncated]"
    return {"added_lines": added, "removed_lines": removed, "preview": preview}


def _fetch_single(
    rt: NetCrawlerRuntime,
    raw_url: str,
    params: NetFetchParams,
    settings: Settings,
    ctx: ToolCall,
    *,
    max_links: int = 60,
) -> dict[str, Any]:
    url = normalize(raw_url)
    if not url:
        return {
            "ok": False,
            "url": raw_url,
            "error": {"code": "bad_url", "message": "net_fetch needs an absolute http(s) url"},
        }
    if denied := rt.check_url(url):
        return {"ok": False, "url": url, "error": {"code": "policy_denied", "message": denied}}

    with rt.ladder(settings) as ladder:
        result = ladder.fetch(
            url,
            mode=params.mode,
            dismiss_gates=True,
            headless=params.headless,
            allow_browser=(params.mode != "http"),
            try_api=True,
            is_interrupted=lambda: ctx.interrupted,
        )

    if not result.ok:
        return {
            "ok": False,
            "url": url,
            "blocked": result.blocked,
            "attempts": result.attempts,
            "error": {
                "code": "fetch_failed",
                "message": rt.safe_error(result.error or "all rungs failed", url),
            },
        }

    if result.is_html and result.text:
        rt.cache_html(url, result.text)
        if result.final_url and result.final_url != url:
            rt.cache_html(result.final_url, result.text)

    doc = extract_document(result, query=params.query)
    if params.query and result.is_html:
        doc["fit_markdown"] = prune_to_markdown(result.text, params.query)

    saved: dict[str, Any] = {"id": 0, "new": False, "changed": False, "prev_content_hash": ""}
    prev_text = ""
    if params.save:
        existing = rt.corpus().get_doc(url=doc.get("final_url") or doc.get("url") or url)
        if existing:
            prev_text = existing.get("markdown") or existing.get("text") or ""
        saved = rt.corpus().upsert_doc(doc)

    payload: dict[str, Any] = {
        "ok": True,
        "url": doc["url"],
        "final_url": doc["final_url"],
        "title": doc["title"],
        "description": doc["description"],
        "lang": doc["lang"],
        "method": doc["method"],
        "provenance": doc["provenance"],
        "gates_clicked": doc["gates_clicked"],
        "words": doc["words"],
        "kind": doc["kind"],
        "content_hash": doc["content_hash"],
        "changed": bool(saved.get("changed")),
        "is_new": bool(saved.get("new")),
        "markdown": compact(doc.get("markdown") or doc.get("text") or "", params.max_chars),
        "links": (doc.get("links") or [])[:max_links],
        "jsonld": doc.get("jsonld") or [],
        "spa_state_keys": sorted((doc.get("spa_state") or {}).keys()),
        "attempts": result.attempts,
        "doc_id": int(saved.get("id") or 0),
    }
    if saved.get("changed") and saved.get("prev_content_hash"):
        payload["prev_content_hash"] = saved["prev_content_hash"]
        if prev_text:
            payload["diff_summary"] = _diff_summary(prev_text, doc.get("markdown") or doc.get("text") or "")
    if params.query and doc.get("fit_markdown"):
        payload["fit_markdown"] = compact(doc["fit_markdown"], params.max_chars)
    return payload


@tools_plugin.tool(
    toolset="netcrawler",
    summary="Fetch one or up to 10 URLs with HTTP-to-stealth-browser escalation",
)
def net_fetch(ctx: ToolCall, params: NetFetchParams) -> str:
    """Fetch ONE url (or a batch of up to 10 via `urls`) and return clean markdown, metadata, links,
    and change-detection flags (`changed`, `is_new`, `prev_content_hash`) against the local corpus.

    This is the tool for a page a plain fetch refused: it escalates from a
    TLS-impersonating HTTP request to a real stealth browser that dismisses
    'you must be 18' age gates, cookie/consent walls and newsletter modals, and waits
    out JavaScript challenges. It also reads PDFs, and recovers client-rendered data
    from embedded state (__NEXT_DATA__ and friends).
    Use mode='browser' to force the browser, mode='http' to stay fast, 'auto' (default)
    to escalate only when needed.
    """
    rt = runtime_for(ctx.services)
    try:
        settings = rt.settings()
        batch_urls = [u for u in (params.urls or []) if str(u).strip()]
        if batch_urls:
            if len(batch_urls) > 10:
                return _err("too_many_urls", "net_fetch batch mode supports at most 10 URLs per call")
            with ThreadPoolExecutor(max_workers=min(4, len(batch_urls))) as pool:
                items = list(
                    pool.map(
                        lambda u: _fetch_single(rt, u, params, settings, ctx, max_links=20),
                        batch_urls,
                    )
                )
            if params.save:
                _maybe_prune(rt, settings)
            succeeded = sum(1 for item in items if item.get("ok"))
            return _json({
                "ok": succeeded > 0,
                "batch": True,
                "count": len(items),
                "succeeded": succeeded,
                "results": items,
            })

        if not params.url.strip():
            return _err("bad_url", "net_fetch needs `url` or a non-empty `urls` list")
        payload = _fetch_single(rt, params.url, params, settings, ctx)
        if params.save and payload.get("ok"):
            _maybe_prune(rt, settings)
        return _json(payload)
    except Exception as exc:
        logger.exception("net_fetch failed")
        return _err("internal", rt.safe_error(exc, params.url))


# ------------------------------------------------------------------ net_search
def _read_one(
    rt: NetCrawlerRuntime,
    url: str,
    settings: Settings,
    max_chars: int,
    ctx: ToolCall,
) -> dict[str, Any]:
    if ctx.interrupted:
        return {"url": url, "ok": False, "error": "interrupted"}
    if denied := rt.check_url(url):
        return {"url": url, "ok": False, "blocked": "policy-denied", "error": denied}
    try:
        with rt.ladder(settings) as ladder:
            result = ladder.fetch(url, try_api=True, is_interrupted=lambda: ctx.interrupted)
        if not result.ok:
            return {
                "url": url,
                "ok": False,
                "blocked": result.blocked,
                "error": rt.safe_error(result.error or "fetch failed", url),
            }
        if result.is_html and result.text:
            rt.cache_html(url, result.text)
        doc = extract_document(result)
        return {
            "url": doc["final_url"],
            "ok": True,
            "title": doc["title"],
            "method": doc["method"],
            "words": doc["words"],
            "kind": doc["kind"],
            "content_hash": doc["content_hash"],
            "simhash": doc["simhash"],
            "text": compact(doc.get("markdown") or doc.get("text") or "", max_chars),
        }
    except Exception as exc:
        return {"url": url, "ok": False, "error": rt.safe_error(exc, url)}


@tools_plugin.tool(
    toolset="netcrawler",
    summary="Keyless federated web search with page reading",
)
def net_search(ctx: ToolCall, params: NetSearchParams) -> str:
    """Search the web with no API key and get back real page content, not just links.

    Queries several free engines in parallel (DuckDuckGo, Bing, Yahoo, Google News,
    Marginalia, optionally SearXNG/Brave/ddgs) and merges them by reciprocal rank.
    By default it also fetches the top results down an anti-bot ladder and returns
    their extracted text, so one call answers a research question.
    Use this instead of web_search when you need the page contents, when results
    must come from several engines, or when a single engine keeps returning nothing.
    """
    rt = runtime_for(ctx.services)
    try:
        query = params.query.strip()
        if not query:
            return _err("empty_query", "net_search needs a query")

        site = params.site.strip()
        search_query = f"{query} site:{site}" if site else query
        settings = rt.settings()

        extra: list[Hit] = []
        if params.use_hermes_search:
            extra = _dispatch_web_search(ctx, search_query, params.limit)

        merged = rt.federation(settings).search(
            search_query,
            limit=params.limit,
            engines=params.engines,
            vertical=params.vertical,
            extra=extra,
        )
        results = merged.get("results") or []
        if site:
            results = [r for r in results if site.lower() in (r.get("url") or "").lower()] or results

        summary: dict[str, Any] = {}
        if params.fetch and results and params.read_count > 0 and not ctx.interrupted:
            window = results[: min(len(results), params.read_count * 3)]
            urls = [r["url"] for r in window]
            with ThreadPoolExecutor(max_workers=min(4, len(urls))) as pool:
                reads = list(pool.map(lambda u: _read_one(rt, u, settings, params.max_chars, ctx), urls))
            corpus = rt.corpus()
            readable_count = 0
            for item, read in zip(window, reads):
                item["read"] = read
                if read.get("ok") and read.get("text"):
                    readable_count += 1
                    corpus.upsert_doc({
                        "url": read["url"],
                        "final_url": read["url"],
                        "title": read.get("title") or "",
                        "text": read["text"],
                        "markdown": read["text"],
                        "method": read.get("method") or "http",
                        "words": read.get("words") or 0,
                        "kind": read.get("kind") or "html",
                        "content_hash": read.get("content_hash") or "",
                        "simhash": read.get("simhash") or 0,
                    })
            summary = {"attempted": len(reads), "readable": readable_count}
            if readable_count:
                _maybe_prune(rt, settings)

        return _json({
            "ok": bool(results),
            "query": query,
            "count": len(results),
            "results": results,
            "engines": merged.get("engines") or {},
            "read_summary": summary,
            "error": None if results else {
                "code": "no_results",
                "message": "every engine returned nothing or was blocked; retry later or narrow the query",
            },
        })
    except Exception as exc:
        logger.exception("net_search failed")
        return _err("internal", rt.safe_error(exc))


# ------------------------------------------------------------------- net_crawl
@tools_plugin.tool(
    toolset="netcrawler",
    summary="Crawl a site into the local searchable corpus",
)
def net_crawl(ctx: ToolCall, params: NetCrawlParams) -> str:
    """Crawl a whole site into the local corpus.

    Discovers URLs from sitemaps, robots.txt and link following, obeys robots.txt
    and crawl-delay, throttles per host, and supports bfs, dfs and best-first
    traversal (best-first ranks links by relevance to 'query' and stops early once
    the relevant part of the site is exhausted).
    Runs as a background job and returns immediately with a job_id — poll it with
    net_status, then search the results with net_corpus.
    """
    rt = runtime_for(ctx.services)
    try:
        corpus = rt.corpus()
        resume_id = params.resume_job_id.strip()
        saved_opts: dict[str, Any] = {}
        if resume_id:
            prev = corpus.get_run(resume_id)
            if not prev:
                return _err("not_found", f"no recorded crawl run {resume_id!r} to resume")
            saved_opts = prev.get("opts") or {}
            if not params.url.strip():
                url = normalize(str(prev.get("seed") or saved_opts.get("seed") or ""))
            else:
                url = normalize(params.url)
        else:
            url = normalize(params.url)

        if not url:
            return _err("bad_url", "net_crawl needs an absolute http(s) url or a valid resume_job_id")
        if denied := rt.check_url(url):
            return _err("policy_denied", denied, url=url)

        include_pat = params.include or str(saved_opts.get("include") or "")
        exclude_pat = params.exclude or str(saved_opts.get("exclude") or "")
        for label, pattern in (("include", include_pat), ("exclude", exclude_pat)):
            if pattern:
                try:
                    re.compile(pattern, re.I)
                except re.error as exc:
                    return _err("bad_regex", f"invalid {label} regex {pattern!r}: {exc}")

        settings = rt.settings()
        options = crawl_jobs.CrawlOptions(
            seed=url,
            max_pages=_int_arg(
                params.max_pages if params.max_pages is not None else saved_opts.get("max_pages"),
                settings.max_pages,
                1,
                2000,
            ),
            max_depth=_int_arg(
                params.max_depth if params.max_depth is not None else saved_opts.get("max_depth"),
                settings.max_depth,
                0,
                8,
            ),
            strategy=params.strategy if (not resume_id or params.strategy != "bfs") else str(saved_opts.get("strategy") or "bfs"),
            include=include_pat,
            exclude=exclude_pat,
            allow_subdomains=params.allow_subdomains if not resume_id else bool(saved_opts.get("allow_subdomains", params.allow_subdomains)),
            use_sitemap=params.use_sitemap if not resume_id else bool(saved_opts.get("use_sitemap", params.use_sitemap)),
            respect_robots=settings.respect_robots if params.respect_robots is None else params.respect_robots,
            query=params.query or str(saved_opts.get("query") or ""),
            allow_browser=params.allow_browser,
            concurrency=_int_arg(
                params.concurrency if params.concurrency is not None else saved_opts.get("concurrency"),
                settings.concurrency,
                1,
                8,
            ),
            deadline_s=params.deadline_s,
            adaptive=params.adaptive,
            refresh=params.refresh,
            resume_job_id=resume_id,
        )
        job = crawl_jobs.start_crawl(corpus, settings, options)

        if params.wait_s > 0:
            started = time.monotonic()
            while job.status in ("pending", "running") and time.monotonic() - started < params.wait_s:
                if ctx.interrupted:
                    job.cancel()
                    break
                time.sleep(0.4)
            payload = job.status_dict()
            payload["ok"] = True
            payload["results"] = (
                rt.corpus().search(options.query, site=host_of(url), limit=5) if options.query else []
            )
            return _json(payload)

        return _ok(
            job_id=job.id,
            status=job.status,
            seed=url,
            note="crawl started in the background; poll net_status(job_id) then search with net_corpus",
        )
    except Exception as exc:
        logger.exception("net_crawl failed")
        return _err("internal", rt.safe_error(exc, params.url))


# ------------------------------------------------------------------ net_status
@tools_plugin.tool(
    toolset="netcrawler",
    summary="Check, list, or cancel NetCrawler crawl jobs",
)
def net_status(ctx: ToolCall, params: NetStatusParams) -> str:
    """Check, list or cancel crawl jobs.

    action='status' (default) reports one job's progress and counters; 'list'
    shows recent jobs; 'cancel' stops a running crawl.
    """
    rt = runtime_for(ctx.services)
    try:
        job_id = params.job_id.strip()
        corpus = rt.corpus()
        if params.action == "list":
            items = [job.status_dict() for job in crawl_jobs.list_jobs()]
            if not items:
                items = corpus.list_runs(limit=10)
            return _ok(jobs=items)
        if not job_id:
            recent = [job.status_dict() for job in crawl_jobs.list_jobs()]
            return _err(
                "missing_job_id",
                "net_status needs a job_id (use action='list' to see recent jobs)",
                jobs=recent or corpus.list_runs(limit=10),
            )
        if params.action == "cancel":
            job = crawl_jobs.get_job(job_id)
            if job is None:
                return _err("not_found", f"no live job {job_id}")
            job.cancel()
            return _ok(job_id=job_id, status="cancelling")
        return _json({"ok": True, **crawl_jobs.job_status(corpus, job_id)})
    except Exception as exc:
        logger.exception("net_status failed")
        return _err("internal", rt.safe_error(exc))


# ----------------------------------------------------------------- net_extract
@tools_plugin.tool(
    toolset="netcrawler",
    summary="Extract structured JSON/CSV records via CSS or XPath",
)
def net_extract(ctx: ToolCall, params: NetExtractParams) -> str:
    """Extract structured records (JSON or CSV) from a page using CSS or XPath selectors.

    Give an optional repeating 'item' container and a field map; each field may be a
    selector string, or {selector|css|xpath, attr, all}. Reuses the recent HTML cache
    when available unless refresh=true; otherwise fetches the page with the full
    anti-bot ladder. Set resolve_urls=true to turn relative href/src attributes into
    absolute URLs.
    """
    rt = runtime_for(ctx.services)
    try:
        spec = params.spec
        if not isinstance(spec, dict) or not (spec.get("fields") or spec.get("columns")):
            return _err("bad_spec", 'spec must include a "fields" map, e.g. {"fields": {"title": "h1"}}')

        html = params.html
        source = params.url
        corpus = rt.corpus()
        url = normalize(params.url) if params.url else None

        if not url and params.doc_id:
            doc = corpus.get_doc(doc_id=params.doc_id)
            if not doc:
                return _err("not_found", f"no corpus document {params.doc_id}")
            url = normalize(doc.get("url") or "")
            source = url or (doc.get("url") or "")

        from_cache = False
        if not html:
            if not url:
                return _err("bad_args", "net_extract needs a url, doc_id or html")
            if not params.refresh:
                cached = rt.get_cached_html(url)
                if cached:
                    html = cached
                    source = url
                    from_cache = True
            if not html:
                if denied := rt.check_url(url):
                    return _err("policy_denied", denied, url=url)
                settings = rt.settings()
                with rt.ladder(settings) as ladder:
                    result = ladder.fetch(url, try_api=True, is_interrupted=lambda: ctx.interrupted)
                if not result.ok:
                    return _json({
                        "ok": False,
                        "url": url,
                        "blocked": result.blocked,
                        "attempts": result.attempts,
                        "error": {
                            "code": "fetch_failed",
                            "message": rt.safe_error(result.error or "fetch failed", url),
                        },
                    })
                html = result.text
                source = result.final_url or url
                if result.is_html and html:
                    rt.cache_html(source, html)

        records = extract_records(html, spec, base_url=source, resolve_urls=params.resolve_urls)
        if params.format == "csv":
            return _ok(
                source=source,
                count=len(records),
                format="csv",
                cached=from_cache,
                csv=records_to_csv(records),
            )
        return _ok(
            source=source,
            count=len(records),
            format="json",
            cached=from_cache,
            records=records,
        )
    except Exception as exc:
        logger.exception("net_extract failed")
        return _err("internal", rt.safe_error(exc, params.url))


# ------------------------------------------------------------------ net_corpus
@tools_plugin.tool(
    toolset="netcrawler",
    summary="Search, inspect, export, delete, or prune the local corpus",
)
def net_corpus(ctx: ToolCall, params: NetCorpusParams) -> str:
    """Query and manage the local crawl corpus (SQLite + FTS5).

    action='search' runs a ranked full-text search with snippets; 'get' returns one
    stored document; 'sites' lists crawled hosts; 'stats' shows totals; 'export'
    writes markdown files for a site or the whole corpus; 'delete' removes a doc or
    site; 'prune' trims oldest documents down to max_docs (or corpus_max_docs).
    """
    rt = runtime_for(ctx.services)
    try:
        corpus = rt.corpus()
        settings = rt.settings()
        action = params.action

        if action == "stats":
            return _ok(stats=corpus.stats())
        if action == "sites":
            return _ok(sites=corpus.list_sites()[: params.limit])
        if action == "get":
            doc = None
            if params.doc_id:
                doc = corpus.get_doc(doc_id=params.doc_id)
            elif params.url:
                doc = corpus.get_doc(url=params.url)
            if not doc:
                return _err("not_found", "no matching document in the corpus")
            doc.pop("links_json", None)
            doc["markdown"] = compact(doc.get("markdown") or "", 12000)
            doc["text"] = compact(doc.get("text") or "", 4000)
            return _ok(doc=doc)
        if action == "delete":
            if params.doc_id:
                removed = corpus.delete_doc(doc_id=params.doc_id)
                return _ok(deleted=removed, doc_id=params.doc_id)
            if params.url:
                removed = corpus.delete_doc(url=params.url)
                return _ok(deleted=removed, url=params.url)
            if params.site.strip():
                removed = corpus.delete_site(params.site)
                return _ok(deleted=removed, site=params.site.strip())
            return _err("bad_args", "action=delete needs doc_id, url, or site")
        if action == "prune":
            cap = params.max_docs if params.max_docs is not None else settings.corpus_max_docs
            removed = corpus.prune(cap)
            corpus.optimize()
            return _ok(pruned=removed, max_docs=cap, stats=corpus.stats())
        if action == "export":
            out_dir = Path(params.path) if params.path else (settings.data_dir / "exports")
            if denied := rt.check_write(out_dir):
                return _err("policy_denied", denied, directory=str(out_dir))
            out_dir.mkdir(parents=True, exist_ok=True)
            rows = corpus.export_docs(site=params.site, limit=params.limit * 50)
            written = 0
            for row in rows:
                safe = "".join(
                    ch if ch.isalnum() or ch in "-_." else "_" for ch in (row.get("title") or "doc")
                )[:80]
                target = out_dir / f"{row['id']:06d}-{safe}.md"
                body = f"# {row.get('title') or row.get('url')}\n\n{row.get('url')}\n\n{row.get('markdown') or ''}\n"
                target.write_text(body, encoding="utf-8")
                written += 1
            return _ok(exported=written, directory=str(out_dir))
        if action == "links":
            if not params.doc_id and not params.url.strip():
                return _err("bad_args", "action=links needs doc_id or url")
            graph = corpus.get_links(
                doc_id=params.doc_id,
                url=params.url.strip() or None,
                direction=params.direction,
                limit=params.limit,
            )
            return _ok(**graph)
        if action == "search":
            query = params.query.strip()
            if not query:
                return _err("empty_query", "action=search needs a query")
            rows = corpus.search(query, site=params.site, limit=params.limit)
            return _ok(query=query, count=len(rows), results=rows)
        return _err("bad_action", f"unknown action {action!r}")
    except Exception as exc:
        logger.exception("net_corpus failed")
        return _err("internal", rt.safe_error(exc))


# --------------------------------------------------------------------- net_api
@tools_plugin.tool(
    toolset="netcrawler",
    summary="Discover and paginate a site's JSON/WordPress API",
)
def net_api(ctx: ToolCall, params: NetApiParams) -> str:
    """Harvest a site's own JSON API instead of paging its HTML.

    Discovers the endpoint (WordPress /wp-json/, <link rel=api>, common /api roots,
    or an explicit endpoint), follows pagination (page=, Link: rel=next, cursor, or
    a next field), maps fields with dotted paths, and stores one corpus document per
    record. On a WordPress site this turns an N-page crawl into roughly N/100 requests.
    """
    rt = runtime_for(ctx.services)
    try:
        url = normalize(params.url)
        if not url:
            return _err("bad_url", "net_api needs an absolute http(s) url")
        if denied := rt.check_url(url):
            return _err("policy_denied", denied, url=url)

        forced = normalize(params.endpoint) if params.endpoint else None
        if forced and (denied := rt.check_url(forced)):
            return _err("policy_denied", denied, url=forced)

        settings = rt.settings()
        items_path = params.items_path.strip()

        with rt.ladder(settings) as ladder:
            if forced:
                forced_kind = params.kind if params.kind in ("wp", "feed") else "json"
                candidates = [api_mod.Endpoint(url=forced, kind=forced_kind)]
                attempts: list[dict[str, Any]] = [{"candidate": forced, "forced": True, "ok": True}]
            else:
                candidates, attempts = api_mod.discover(ladder, url, params.kind)

            chosen = None
            for candidate in candidates:
                if ctx.interrupted:
                    return _err("interrupted", "net_api interrupted by user", url=url, attempts=attempts)
                result = api_mod.probe(
                    ladder, candidate, per_page=params.per_page, items_path=items_path
                )
                attempts.append({
                    "candidate": candidate.url,
                    "kind": candidate.kind,
                    "ok": result.ok,
                    "items_path": result.items_path,
                    "sample_keys": sorted(result.sample)[:12] if result.sample else [],
                    "total": result.total,
                    "total_pages": result.total_pages,
                    "error": result.error,
                })
                if result.ok:
                    chosen = result
                    break

            if chosen is None:
                return _json({
                    "ok": False,
                    "url": url,
                    "attempts": attempts,
                    "error": {
                        "code": "no_api",
                        "message": "no JSON record list found; fall back to net_fetch or net_crawl",
                    },
                })

            endpoint = chosen.endpoint
            allowed, crawl_delay = api_mod.robots_allow(ladder, endpoint.url)
            if settings.respect_robots and not allowed:
                return _json({
                    "ok": False,
                    "url": url,
                    "endpoint": endpoint.url,
                    "attempts": attempts,
                    "error": {"code": "robots_disallowed", "message": "robots.txt disallows this path"},
                })

            start = endpoint.url
            if endpoint.kind == "wp":
                sep = "&" if "?" in start else "?"
                start = f"{start}{sep}per_page={params.per_page}&page=1"

            delay_s = max(crawl_delay, settings.request_delay_ms / 1000.0)
            first_page = api_mod.PageResult(
                url=start, items=chosen.items, next_url=chosen.next_url, status=200
            )
            pages, errors = api_mod.page_through(
                ladder,
                start,
                max_pages=params.max_pages,
                max_items=params.max_items,
                per_page=params.per_page,
                items_path=items_path or chosen.items_path,
                delay_s=delay_s,
                first=first_page,
                is_interrupted=lambda: ctx.interrupted,
            )

        records = [item for page in pages for item in page.items][: params.max_items]
        if params.fields:
            fields = {str(k): str(v) for k, v in params.fields.items()}
        else:
            fields = (
                dict(api_mod.WP_FIELDS)
                if endpoint.kind == "wp"
                else api_mod.auto_fields(chosen.sample)
            )

        stored = 0
        new_docs = 0
        sample: list[dict[str, Any]] = []
        if params.store:
            corpus = rt.corpus()
            for index, record in enumerate(records):
                mapped = api_mod.map_record(record, fields)
                if len(sample) < 3:
                    sample.append(mapped)
                outcome = corpus.upsert_doc(api_mod.record_doc(mapped, record, endpoint.url, index))
                stored += 1
                if outcome.get("new"):
                    new_docs += 1
            if stored:
                _maybe_prune(rt, settings)
        else:
            for record in records[:3]:
                sample.append(api_mod.map_record(record, fields))

        return _ok(
            url=url,
            endpoint=endpoint.url,
            kind=endpoint.kind,
            collection=endpoint.collection,
            items_path=chosen.items_path,
            fields=fields,
            pages=len(pages),
            records=len(records),
            stored=stored,
            new_documents=new_docs,
            reported_total=chosen.total,
            reported_pages=chosen.total_pages,
            page_urls=[page.url for page in pages][:10],
            sample=sample,
            attempts=attempts,
            errors=errors[:5],
        )
    except Exception as exc:
        logger.exception("net_api failed")
        return _err("internal", rt.safe_error(exc, params.url))


# ---------------------------------------------------------------- pack browser
@tools_plugin.tool(
    toolset="netcrawler",
    summary="Render a page in the pack browser with session & flow capture",
)
def net_browse(ctx: ToolCall, params: NetBrowseParams) -> str:
    """Render a page in a real Chrome the browser-pack owns, then store it in the corpus.

    Unlike net_fetch this browser has its own profile and devtools socket, so you can
    (a) render JavaScript-heavy pages the HTTP rung cannot read, (b) render AS a stored
    session by passing session=<id> so a logged-in view comes back without a human
    logging in, and (c) get the page's network traffic listed with a capture_id that
    net_replay can re-issue. Use net_session first to capture or list sessions.
    """
    rt = runtime_for(ctx.services)
    try:
        url = normalize(params.url)
        if not url:
            return _err("bad_url", "net_browse needs an absolute http(s) url")
        if denied := rt.check_url(url):
            return _err("policy_denied", denied, url=url)

        settings = rt.settings()
        ready, reason = pack_mod.available(settings.pack_home)
        if not ready:
            return _err("pack_unavailable", reason)

        payload = pack_mod.render(
            url,
            session=params.session,
            headless=params.headless,
            max_flows=params.max_flows,
            timeout_s=params.timeout_s,
            pack_home_dir=settings.pack_home,
        )
        if not payload.get("ok"):
            return _json({"ok": False, "url": url, "error": payload.get("error")})

        html = payload.get("html") or ""
        text = payload.get("text") or ""
        status = int(payload.get("status") or 0)
        final_url = payload.get("final_url") or url
        if html:
            rt.cache_html(url, html)
            if final_url != url:
                rt.cache_html(final_url, html)

        result = FetchResult(
            url=url,
            final_url=final_url,
            status=status,
            ok=200 <= status < 400,
            content=html.encode("utf-8", errors="replace"),
            text=html,
            headers={str(k).lower(): v for k, v in (payload.get("headers") or {}).items()},
            content_type="text/html",
            method="pack-browser",
            provenance="live",
        )
        doc = extract_document(result, query=params.query)
        if text:
            doc["text"] = text
        saved_id = 0
        if params.save:
            saved_id = rt.corpus().upsert_doc(doc).get("id", 0)
            _maybe_prune(rt, settings)

        return _ok(
            url=url,
            final_url=doc.get("final_url"),
            title=doc.get("title") or payload.get("title") or "",
            status=status,
            method="pack-browser",
            session_used=payload.get("session_used") or "",
            capture_id=payload.get("capture_id") or 0,
            flows=payload.get("flows") or [],
            words=doc.get("words"),
            doc_id=saved_id,
            markdown=compact(text or doc.get("text") or "", params.max_chars),
        )
    except Exception as exc:
        logger.exception("net_browse failed")
        return _err("internal", rt.safe_error(exc, params.url))


@tools_plugin.tool(
    toolset="netcrawler",
    summary="Capture, list, inspect, fork, or trace pack browser sessions",
)
def net_session(ctx: ToolCall, params: NetSessionParams) -> str:
    """Work with browser sessions as artifacts.

    A session is one hashed file carrying cookies, DOM storage and IndexedDB, plus
    an explicit list of the planes it could not carry. action='capture' freezes a live
    (public) page visit; 'list' shows the store; 'show' inspects one; 'fork' applies
    one to a fresh empty profile and reports what landed; 'lineage' shows provenance.
    """
    rt = runtime_for(ctx.services)
    try:
        settings = rt.settings()
        ready, reason = pack_mod.available(settings.pack_home)
        if not ready:
            return _err("pack_unavailable", reason)

        action = params.action
        if action == "list":
            payload = pack_mod.session_list(pack_home_dir=settings.pack_home)
        elif action == "capture":
            url = normalize(params.url)
            if not url:
                return _err("bad_url", "action=capture needs a url")
            if denied := rt.check_url(url):
                return _err("policy_denied", denied, url=url)
            payload = pack_mod.session_capture(
                url, label=params.label, wait_s=params.wait_s, pack_home_dir=settings.pack_home
            )
        elif action == "show":
            payload = pack_mod.session_show(params.id, pack_home_dir=settings.pack_home)
        elif action == "fork":
            url = normalize(params.url) if params.url else ""
            if url and (denied := rt.check_url(url)):
                return _err("policy_denied", denied, url=url)
            payload = pack_mod.session_fork(params.id, url or "", pack_home_dir=settings.pack_home)
        elif action == "lineage":
            payload = pack_mod.session_lineage(params.id, pack_home_dir=settings.pack_home)
        else:
            return _err("bad_action", f"unknown action {action!r}")

        if not payload.get("ok"):
            return _json({"ok": False, "action": action, "error": payload.get("error")})
        payload["note"] = (
            "a session is one file; pass its id as net_browse(session=...) "
            "to render as that identity"
        )
        return _json(payload)
    except Exception as exc:
        logger.exception("net_session failed")
        return _err("internal", rt.safe_error(exc, params.url))


@tools_plugin.tool(
    toolset="netcrawler",
    summary="Replay and diff captured HTTP requests with mutations",
)
def net_replay(ctx: ToolCall, params: NetReplayParams) -> str:
    """The bisect primitive: re-issue a request with one variable changed and diff the answers.

    Seed from a net_browse capture (capture_id + flow index) or give a url and headers
    directly, then mutate a header, header ORDER, cookie set or body. action='diff'
    compares two recorded replays field by field.
    """
    rt = runtime_for(ctx.services)
    try:
        settings = rt.settings()
        ready, reason = pack_mod.available(settings.pack_home)
        if not ready:
            return _err("pack_unavailable", reason)

        action = params.action
        if action == "diff":
            payload = pack_mod.replay_diff(
                int(params.a or 0), int(params.b or 0), pack_home_dir=settings.pack_home
            )
        elif action == "send":
            url = normalize(params.url) if params.url else ""
            if url and (denied := rt.check_url(url)):
                return _err("policy_denied", denied, url=url)
            if params.change_url:
                mutated_url = normalize(params.change_url) or params.change_url
                if denied := rt.check_url(mutated_url):
                    return _err("policy_denied", denied, url=mutated_url)

            payload = pack_mod.replay_send(
                pack_home_dir=settings.pack_home,
                capture_id=params.capture_id,
                flow=params.flow,
                url=url or "",
                method=params.method,
                headers=[list(h) for h in (params.headers or [])],
                body=params.body,
                mutations={
                    "method": params.change_method,
                    "url": params.change_url,
                    "set_headers": params.set_headers,
                    "drop_headers": params.drop_headers,
                    "header_order": params.header_order,
                    "body": params.change_body,
                    "body_replace": params.body_replace,
                },
                label=params.label,
                timeout_s=params.timeout_s,
            )
        else:
            return _err("bad_action", f"unknown action {action!r}")

        if not payload.get("ok"):
            return _json({"ok": False, "action": action, "error": payload.get("error")})
        return _json(payload)
    except Exception as exc:
        logger.exception("net_replay failed")
        return _err("internal", rt.safe_error(exc, params.url))


# -------------------------------------------------------------------- net_probe
def _header_pairs(values: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in values or []:
        if ":" in item:
            name, _, value = item.partition(":")
            if name.strip():
                out[name.strip()] = value.strip()
    return out


@tools_plugin.tool(
    toolset="netcrawler",
    summary="Probe URL matrices, harvest JS API endpoints, or inspect JWTs",
)
def net_probe(ctx: ToolCall, params: NetProbeParams) -> str:
    """Recon on a site's edges — URL variant matrices, JS bundle endpoint harvesting, and JWT inspection.

    mode='matrix' issues a ranged GET (or HEAD) against N URL variants (base + paths,
    or a {value} template) and returns a status/size/type/redirect table.
    mode='endpoints' pulls the page's script bundles and mines them for API paths.
    mode='jwt' decodes a token (alg, claims, expiry) and optionally tests an HS256
    signature against a wordlist.
    """
    rt = runtime_for(ctx.services)
    try:
        settings = rt.settings()
        headers = _header_pairs(params.headers)
        referer = params.referer

        if params.mode == "matrix":
            urls = probe_mod.build_variants(
                params.url,
                paths=params.paths or [],
                template=params.template,
                values=params.values or [],
            )
            if not urls:
                return _err("bad_args", "matrix needs url+paths, or template+values")
            if len(urls) > 200:
                urls = urls[:200]
            for target in urls:
                if denied := rt.check_url(target):
                    return _err("policy_denied", denied, url=target)
            with HttpClient(settings) as client:
                rows = probe_mod.probe_matrix(
                    client,
                    urls,
                    headers=headers,
                    referer=referer,
                    range_bytes=params.range_bytes,
                    follow=params.follow,
                    method=params.method,
                    is_interrupted=lambda: ctx.interrupted,
                )
            counts: dict[str, int] = {}
            for row in rows:
                key = str(row.get("status", 0))
                counts[key] = counts.get(key, 0) + 1
            return _ok(mode="matrix", count=len(rows), status_counts=counts, rows=rows)

        if params.mode == "endpoints":
            url = normalize(params.url)
            if not url:
                return _err("bad_url", "endpoints needs a page url")
            if denied := rt.check_url(url):
                return _err("policy_denied", denied, url=url)
            with HttpClient(settings) as client:
                payload = probe_mod.harvest(
                    client,
                    url,
                    max_scripts=params.max_scripts,
                    referer=referer,
                    headers=headers,
                    is_interrupted=lambda: ctx.interrupted,
                )
            payload["ok"] = True
            payload["mode"] = "endpoints"
            return _json(payload)

        if params.mode == "jwt":
            token = params.token.strip()
            if not token:
                return _err("bad_args", "jwt needs a token")
            decoded = probe_mod.decode_jwt(token)
            decoded["mode"] = "jwt"
            if params.wordlist and decoded.get("ok"):
                decoded["crack"] = probe_mod.crack_hs256(token, params.wordlist)
            return _json(decoded)

        return _err("bad_mode", f"unknown mode {params.mode!r}; use matrix, endpoints or jwt")
    except Exception as exc:
        logger.exception("net_probe failed")
        return _err("internal", rt.safe_error(exc, params.url))
