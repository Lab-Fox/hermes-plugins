---
name: netcrawler
description: "Crawl sites, clear gates, search keyless, harvest APIs, and probe endpoints with netcrawler."
version: 2.2.0
author: Fox, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Crawler, Scraping, Anti-Bot, Search, Corpus, Research]
    related_skills: [scrapling, blocked-page-recovery, grounded-citations]
---

# NetCrawler

An 11-tool keyless internet layer for Hermes v1.1+: federated multi-engine
search, single-page fetching down a TLS-impersonating HTTP → stealth browser →
archive ladder (clearing age/consent gates and JS challenges), site crawling
with sitemaps and adaptive stopping, CSS/XPath structured extraction, JSON/WP
API harvesting, browser-pack session rendering & request replay, edge probing,
and a persistent SQLite+FTS5 corpus.

Every tool returns JSON with `ok`. On failure read `error.code`, `blocked`, and
`attempts` — `attempts` says exactly which rung was tried and why it failed.

## When to Use

- A plain fetch fails, or the page shows an age gate, cookie wall, or JS
  challenge → `net_fetch`.
- You need page *content*, not just links, for a research question →
  `net_search` (searches several engines and reads the top hits).
- One engine keeps returning nothing, or results must be cross-checked →
  `net_search` with `engines` or `vertical`.
- A site exposes a WordPress or JSON API → `net_api` first (100× cheaper than
  crawling HTML).
- The user asks about a whole site, docs tree, blog, or changelog →
  `net_crawl`, then `net_corpus`.
- You need fields out of a listing/detail page (prices, titles, dates) →
  `net_extract` (reuses cached HTML from `net_fetch` automatically).
- You need to render as a saved browser session or capture/replay exact HTTP
  flows → `net_session`, `net_browse`, `net_replay`.
- You are auditing URL variants, JS bundle endpoints, or JWTs → `net_probe`.
- A previous session crawled something and you need it again → `net_corpus`.

## Tools

| Tool | Use |
|---|---|
| `net_search` | `query`, `limit`, `fetch`, `read_count`, `vertical` (web/news/reference/code/papers/discussions), `engines`, `site`, `use_hermes_search`, `max_chars` |
| `net_fetch` | `url` or `urls` (batch up to 10), `mode` (auto/http/browser), `headless`, `save`, `query`, `max_chars`; returns `changed`, `prev_content_hash`, and `diff_summary` on updates |
| `net_crawl` | `url`, `resume_job_id`, `max_pages`, `max_depth`, `strategy` (bfs/dfs/best-first), `query`, `include`, `exclude`, `refresh`, `wait_s` (auto-seeds from sitemaps + `/llms.txt`) |
| `net_status` | `job_id`, `action` (status/list/cancel) |
| `net_extract` | `url`/`doc_id`/`html`, `spec` = `{item, fields}`, `format` (json/csv), `refresh`, `resolve_urls` |
| `net_api` | `url`, `endpoint`, `kind` (auto/wp/json/feed — supports WP REST, JSON APIs, and RSS/Atom feeds), `items_path`, `fields`, `per_page`, `max_pages`, `max_items`, `store` |
| `net_corpus` | `action` (search/get/sites/stats/links/export/delete/prune), `query`, `site`, `doc_id`, `url`, `direction` (both/out/in), `path`, `max_docs` |
| `net_browse` | `url`, `session`, `query`, `save`, `headless`, `max_flows`, `max_chars`, `timeout_s` |
| `net_session` | `action` (list/capture/show/fork/lineage), `url`, `id`, `label`, `wait_s` |
| `net_replay` | `action` (send/diff), `capture_id`, `flow`, `url`, `method`, `headers`, `set_headers`, `drop_headers`, `header_order`, `body_replace`, `a`, `b` |
| `net_probe` | `mode` (matrix/endpoints/jwt); matrix: `url`+`paths` or `template`+`values`, `range_bytes`, `method` (GET/HEAD), `follow`; endpoints: `url`, `max_scripts`; jwt: `token`, `wordlist` |

## Commands & Provider

- **Slash command:** `/netcrawler [status|search <query>|sites|jobs|prune]` — instant status,
  zero-token local corpus search, corpus overview, live crawl jobs, or pruning.
- **CLI:** `hermes netcrawler [status|search|fetch|corpus|prune]`.
- **Web provider:** NetCrawler also registers a keyless `WebSearchProvider`
  (`name: netcrawler`) usable via `web.backend: netcrawler` in `config.yaml`.

## Procedure

1. **Single page.** `net_fetch(url)`. If `ok` is false, read `attempts`: an
   `http` entry with `blocked: "challenge-page"` means the site fights clients —
   retry with `mode="browser"`. A `no-snapshot` archive entry means the page is
   genuinely unavailable.
2. **Research question.** `net_search(query, read_count=3)`. Check
   `read_summary.readable` — if 0, the hits were redirect stubs; rerun with
   `vertical="news"`, `vertical="discussions"`, or different `engines`.
3. **Structured site first.** Before crawling a blog, store or directory, run
   `net_api(url, max_pages=5)`. WordPress sites are detected from
   `<link rel="https://api.w.org/">` and served from `/wp-json/wp/v2/posts`;
   other JSON endpoints (including cursor-paginated APIs) are found too. Reach
   for `net_crawl` only when `net_api` returns `no_api`.
4. **Whole site.** `net_crawl(url, query="<what you want>", max_pages=60,
   max_depth=2, strategy="best-first")`. Poll `net_status(job_id)` until `done`,
   then query with `net_corpus(action="search", query=..., site=host)`.
5. **Structured extraction.** Inspect one page (`net_fetch`), then call
   `net_extract(url, spec={"item": "<container>", "fields": {...}})` — it reuses
   the cached HTML from `net_fetch` automatically (pass `refresh=true` to re-fetch,
   `resolve_urls=true` to absolutize `href`/`src`).
6. **Reuse & cleanup.** Check `net_corpus(action="sites")` before re-crawling.
   Use `net_corpus(action="delete", site=...)` or `action="prune"` to drop stale
   data.
7. **Sessions & bisect replay.** Use `net_session(action="list")` to find saved
   identities, `net_browse(url, session=<id>)` to render and capture flows, and
   `net_replay` to mutate one header/cookie/body field and `diff` responses.
8. **Probing a paywall or API surface.**
   - `net_probe(mode="endpoints", url=page)` → mine JS bundles for API paths.
   - `net_probe(mode="matrix", url=base, paths=[...])` → ranged GET/HEAD status
     table (keep default `range_bytes=1024` for media).
   - `net_probe(mode="jwt", token=..., wordlist=[...])` → inspect claims/expiry
     and test candidate HS256 secrets.

## Pitfalls

- **Do not poll `net_status` in a tight loop.** Sleep between checks or do other
  work.
- **`text` in `net_corpus` hits is a snippet.** Use `action="get"` for full
  markdown.
- **A snapshot is not live content.** If `provenance` is `snapshot`, say so and
  note the snapshot timestamp.
- **Policy guards apply.** URLs blocked by Hermes' website policy or pointing at
  cloud metadata endpoints are refused with `policy_denied`. Exports outside
  allowed paths are checked against Hermes' write policy.
- **A JWT secret miss rules out only that wordlist**, never proves unforgeability.
- **Never point `matrix` at large media with `range_bytes=0`** unless using
  `method="HEAD"`.
