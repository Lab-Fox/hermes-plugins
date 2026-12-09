"""Tool schemas — exactly what the model reads."""

NET_SEARCH = {
    "name": "net_search",
    "description": (
        "Search the web with no API key and get back real page content, not just links. "
        "Queries several free engines in parallel (DuckDuckGo, Bing, Yahoo, Google News, "
        "Marginalia, optionally SearXNG/Brave/ddgs) and merges them by reciprocal rank. "
        "By default it also fetches the top results down an anti-bot ladder and returns "
        "their extracted text, so one call answers a research question. "
        "Use this instead of web_search when you need the page contents, when results "
        "must come from several engines, or when a single engine keeps returning nothing."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search query."},
            "limit": {"type": "integer", "description": "Number of ranked results (default 8, max 30)."},
            "fetch": {
                "type": "boolean",
                "description": "Fetch and extract the top results (default true). Set false for links only.",
            },
            "read_count": {
                "type": "integer",
                "description": "How many of the top results to actually fetch (default 3, max 8).",
            },
            "vertical": {
                "type": "string",
                "enum": ["web", "news", "reference", "code", "papers", "discussions"],
                "description": "Restrict or extend the source set: news, Wikipedia, Stack Overflow, arXiv, Reddit/HN.",
            },
            "engines": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional engine allow-list, e.g. ['ddg-html','bing-rss']. Omit for all.",
            },
            "site": {
                "type": "string",
                "description": "Restrict results to a domain (appended as a site: operator and post-filtered).",
            },
            "use_hermes_search": {
                "type": "boolean",
                "description": "Also include the configured Hermes web_search provider as a voter (default true).",
            },
            "max_chars": {
                "type": "integer",
                "description": "Cap for each fetched page's returned text (default 4000).",
            },
        },
        "required": ["query"],
    },
}

NET_FETCH = {
    "name": "net_fetch",
    "description": (
        "Fetch ONE url and return its clean markdown, metadata and links. "
        "This is the tool for a page a plain fetch refused: it escalates from a "
        "TLS-impersonating HTTP request to a real stealth browser that dismisses "
        "'you must be 18' age gates, cookie/consent walls and newsletter modals, and waits "
        "out JavaScript challenges. It also reads PDFs, and recovers client-rendered data "
        "from embedded state (__NEXT_DATA__ and friends). "
        "Use mode='browser' to force the browser, mode='http' to stay fast, 'auto' (default) to escalate only when needed."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Absolute http(s) URL."},
            "mode": {"type": "string", "enum": ["auto", "http", "browser"], "description": "Fetch strategy (default auto)."},
            "headless": {"type": "boolean", "description": "Run the browser headless (default true)."},
            "save": {"type": "boolean", "description": "Store the document in the local corpus (default true)."},
            "query": {"type": "string", "description": "Optional focus query: also returns a pruned 'fit_markdown'."},
            "max_chars": {"type": "integer", "description": "Cap for returned markdown (default 12000)."},
        },
        "required": ["url"],
    },
}

NET_CRAWL = {
    "name": "net_crawl",
    "description": (
        "Crawl a whole site into the local corpus. Discovers URLs from sitemaps, robots.txt "
        "and link following, obeys robots.txt and crawl-delay, throttles per host, and "
        "supports bfs, dfs and best-first traversal (best-first ranks links by relevance to "
        "'query' and stops early once the relevant part of the site is exhausted). "
        "Runs as a background job and returns immediately with a job_id — poll it with "
        "net_status, then search the results with net_corpus."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Seed URL (site root or a section)."},
            "max_pages": {"type": "integer", "description": "Page cap (default 40, max 2000)."},
            "max_depth": {"type": "integer", "description": "Link depth (default 2, max 8)."},
            "strategy": {"type": "string", "enum": ["bfs", "dfs", "best-first"], "description": "Traversal order (default bfs)."},
            "query": {"type": "string", "description": "What you are looking for — drives best-first ranking, fit_markdown and adaptive stopping."},
            "include": {"type": "string", "description": "Regex: only URLs matching this."},
            "exclude": {"type": "string", "description": "Regex: skip URLs matching this."},
            "use_sitemap": {"type": "boolean", "description": "Seed from sitemaps (default true)."},
            "respect_robots": {"type": "boolean", "description": "Obey robots.txt (default true)."},
            "allow_browser": {"type": "boolean", "description": "Allow browser escalation during the crawl (default true)."},
            "allow_subdomains": {"type": "boolean", "description": "Stay within the registrable domain (default true)."},
            "concurrency": {"type": "integer", "description": "Parallel fetches (default 4, max 8)."},
            "deadline_s": {"type": "integer", "description": "Wall-clock budget for the whole crawl (default 600)."},
            "adaptive": {"type": "boolean", "description": "Stop early when pages stop adding new relevant terms (default true)."},
            "wait_s": {"type": "integer", "description": "If >0, block up to this many seconds and return the final summary."},
        },
        "required": ["url"],
    },
}

NET_STATUS = {
    "name": "net_status",
    "description": (
        "Check, list or cancel crawl jobs. action='status' (default) reports one job's progress "
        "and counters; 'list' shows recent jobs; 'cancel' stops a running crawl."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "Job id from net_crawl."},
            "action": {"type": "string", "enum": ["status", "list", "cancel"], "description": "What to do (default status)."},
        },
        "required": [],
    },
}

NET_EXTRACT = {
    "name": "net_extract",
    "description": (
        "Extract structured records (JSON or CSV) from a page using CSS or XPath selectors. "
        "Give an optional repeating 'item' container and a field map; each field may be a "
        "selector string, or {selector, attr, all}. If the page is not already in the corpus "
        "it is fetched first (with the full anti-bot ladder). Optionally MCP-style pagination "
        "is not supported: call it per page."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Page URL (fetched if not already stored)."},
            "doc_id": {"type": "integer", "description": "Alternatively: a corpus document id."},
            "spec": {
                "type": "object",
                "description": (
                    "Extraction spec: {item: 'css selector', fields: {name: 'sel' | "
                    "{selector, attr, all}}, limit: n}"
                ),
            },
            "format": {"type": "string", "enum": ["json", "csv"], "description": "Output format (default json)."},
            "refresh": {"type": "boolean", "description": "Re-fetch even if the URL is already stored."},
        },
        "required": ["spec"],
    },
}

NET_API = {
    "name": "net_api",
    "description": (
        "Harvest a site's own JSON API instead of paging its HTML. It discovers the endpoint "
        "(WordPress /wp-json/, <link rel=api>, common /api roots, or an explicit endpoint), "
        "follows pagination (page=, Link: rel=next, or a next field), maps fields with dotted "
        "paths, and stores one corpus document per record. On a WordPress site this turns an "
        "N-page crawl into roughly N/100 requests. Returns the endpoint used, records seen and "
        "stored, the field map and a sample."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Site root, any page on the site, or a JSON endpoint."},
            "endpoint": {"type": "string", "description": "Explicit API collection URL; skips discovery."},
            "kind": {"type": "string", "enum": ["auto", "wp", "json"], "description": "Dialect hint (default auto)."},
            "items_path": {
                "type": "string",
                "description": "Dotted path to the record list, e.g. 'data.items'. Auto-detected by default.",
            },
            "fields": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": (
                    "Field map {name: dotted.path}. Defaults to the WordPress set "
                    "(title, url, date, excerpt) or every scalar on the first record."
                ),
            },
            "per_page": {"type": "integer", "description": "Records per request on page-style APIs (default 100, max 100)."},
            "max_pages": {"type": "integer", "description": "Page cap (default 5, max 50)."},
            "max_items": {"type": "integer", "description": "Record cap (default 200, max 5000)."},
            "store": {"type": "boolean", "description": "Store each record in the corpus (default true)."},
        },
        "required": ["url"],
    },
}


NET_CORPUS = {
    "name": "net_corpus",
    "description": (
        "Query and manage the local crawl corpus (SQLite + FTS5). action='search' runs a "
        "ranked full-text search with snippets; 'get' returns one stored document; 'sites' "
        "lists crawled hosts; 'stats' shows totals; 'export' writes markdown files for a site "
        "or the whole corpus. Use it after net_crawl or net_fetch to retrieve what was saved, "
        "across sessions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["search", "get", "sites", "stats", "export"],
                "description": "Operation (default search).",
            },
            "query": {"type": "string", "description": "Full-text query for action=search."},
            "site": {"type": "string", "description": "Restrict to a host substring."},
            "limit": {"type": "integer", "description": "Max rows (default 10)."},
            "doc_id": {"type": "integer", "description": "Document id for action=get."},
            "url": {"type": "string", "description": "URL for action=get."},
            "path": {"type": "string", "description": "Output directory for action=export."},
        },
        "required": [],
    },
}

NET_BROWSE = {
    "name": "net_browse",
    "description": (
        "Render a page in a real Chrome the plugin owns, then store it in the corpus. "
        "Unlike net_fetch this browser has its own profile and devtools socket, so you can "
        "(a) render JavaScript-heavy pages the HTTP rung cannot read, (b) render AS a stored "
        "session by passing session=<id> so a logged-in view comes back without a human "
        "logging in, and (c) get the page's network traffic listed with a capture_id that "
        "net_replay can re-issue. Use net_session first to capture or list sessions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "Page to render."},
            "session": {"type": "string", "description": "Session id from net_session to render as that identity."},
            "query": {"type": "string", "description": "Focus the extracted markdown on this query."},
            "save": {"type": "boolean", "description": "Store the page in the corpus (default true)."},
            "headless": {"type": "boolean", "description": "Headless render (default true)."},
            "max_flows": {"type": "integer", "description": "How many network requests to list (default 120)."},
            "max_chars": {"type": "integer", "description": "Cap for returned markdown (default 12000)."},
            "timeout_s": {"type": "number", "description": "Hard deadline for the render (default 90)."},
        },
        "required": ["url"],
    },
}

NET_SESSION = {
    "name": "net_session",
    "description": (
        "Work with browser sessions as artifacts. A session is one hashed file carrying "
        "cookies, DOM storage and IndexedDB, plus an explicit list of the planes it could not "
        "carry. action='capture' freezes a live (public) page visit; 'list' shows the store; "
        "'show' inspects one; 'fork' applies one to a fresh empty profile and reports what "
        "landed. Capturing a LOGGED-IN session needs a human at the keyboard -- use "
        "`python session.py capture --interactive` in the pack folder for that, then "
        "net_browse(session=<id>)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "capture", "show", "fork", "lineage"],
                "description": "Operation (default list). lineage shows where a session came from and what it produced.",
            },
            "url": {"type": "string", "description": "Page for action=capture, or page to open for action=fork."},
            "id": {"type": "string", "description": "Session id (first 12 chars is enough) for show/fork."},
            "label": {"type": "string", "description": "Label for action=capture."},
            "wait_s": {"type": "number", "description": "Settle time before capturing (default 3)."},
        },
        "required": [],
    },
}

NET_REPLAY = {
    "name": "net_replay",
    "description": (
        "The bisect primitive: re-issue a request with exactly one thing changed and diff the "
        "answers. Seed from a net_browse capture (capture_id + flow index) or give a url and "
        "headers directly, then mutate a header, header ORDER, cookie set or body. "
        "action='diff' compares two recorded replays field by field. This is how you find out "
        "which signal a wall actually keys on, instead of guessing."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["send", "diff"], "description": "Operation (default send)."},
            "capture_id": {"type": "integer", "description": "Capture to seed the request from."},
            "flow": {"type": "integer", "description": "Index within that capture (default 0)."},
            "url": {"type": "string", "description": "Request url when not seeding from a capture."},
            "method": {"type": "string", "description": "HTTP method (default GET)."},
            "headers": {
                "type": "array",
                "items": {"type": "array", "items": {"type": "string"}},
                "description": "Ordered [name, value] pairs for a manual request. Order is preserved.",
            },
            "body": {"type": "string", "description": "Request body for a manual request."},
            "set_headers": {
                "type": "array", "items": {"type": "string"},
                "description": "Headers to add or replace, e.g. ['Referer: https://x/'].",
            },
            "drop_headers": {"type": "array", "items": {"type": "string"}, "description": "Headers to remove."},
            "header_order": {
                "type": "string",
                "description": "Comma-separated header names to move to the front, in that order.",
            },
            "body_replace": {
                "type": "array", "items": {"type": "string"},
                "description": "[old, new] substring replacement inside the body.",
            },
            "change_method": {"type": "string", "description": "Mutate the method."},
            "change_url": {"type": "string", "description": "Mutate the url."},
            "change_body": {"type": "string", "description": "Replace the whole body."},
            "label": {"type": "string", "description": "Label for this replay."},
            "a": {"type": "integer", "description": "First replay id for action=diff."},
            "b": {"type": "integer", "description": "Second replay id for action=diff."},
            "timeout_s": {"type": "number", "description": "Request timeout (default 30)."},
        },
        "required": [],
    },
}

NET_PROBE = {
    "name": "net_probe",
    "description": (
        "Recon on a site's edges — the three moves a paywall/API audit needs, none of which "
        "is 'fetch a page'. mode='matrix' issues a ranged GET against N URL variants "
        "(base + paths, or a {value} template) and returns a status/size/type/redirect table, "
        "so 'the teaser is public' and 'the scene is public' stop being the same claim. "
        "mode='endpoints' pulls the page's script bundles and mines them for API paths — "
        "that list is the attack surface. mode='jwt' decodes a token (alg, claims, expiry) "
        "and, given a wordlist, tests an HS256 signature for a guessable secret. "
        "Send auth with headers=['Cookie: <name>=<value>'] or ['Authorization: Bearer <token>'] to probe as "
        "a logged-in user."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["matrix", "endpoints", "jwt"],
                "description": "matrix = URL variant table; endpoints = JS bundle harvest; jwt = decode/crack.",
            },
            "url": {
                "type": "string",
                "description": "matrix: base URL (a file URL's directory is used). endpoints: page URL.",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "matrix: relative paths or absolute URLs to test against the base.",
            },
            "template": {
                "type": "string",
                "description": "matrix: full URL with {value} placeholder, expanded once per value.",
            },
            "values": {
                "type": "array",
                "items": {"type": "string"},
                "description": "matrix: values substituted into template.",
            },
            "headers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Headers as 'Name: value' strings, applied to every request.",
            },
            "referer": {"type": "string", "description": "Referer to send (some CDNs gate on it)."},
            "range_bytes": {
                "type": "integer",
                "description": "Bytes requested per variant (default 1024). 0 sends no Range header.",
            },
            "follow": {"type": "boolean", "description": "Follow redirects (default true)."},
            "max_scripts": {"type": "integer", "description": "endpoints: bundle cap (default 25)."},
            "token": {"type": "string", "description": "jwt: the token to inspect."},
            "wordlist": {
                "type": "array",
                "items": {"type": "string"},
                "description": "jwt: candidate HS256 secrets to test.",
            },
        },
        "required": ["mode"],
    },
}

ALL = [NET_SEARCH, NET_FETCH, NET_CRAWL, NET_STATUS, NET_EXTRACT, NET_CORPUS,
       NET_BROWSE, NET_SESSION, NET_REPLAY, NET_PROBE]