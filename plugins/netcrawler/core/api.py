"""API-first ingestion.

Most content sites expose their data far more cheaply than their HTML: WordPress
ships a REST API at ``/wp-json/``, and a large share of the rest serves JSON from
``/api/``. One API page can carry a hundred records where one HTML page carries
one, so discovering the endpoint turns a 18,000-request crawl into ~200.

This module finds the endpoint, pages through it, maps fields and turns each
record into a corpus document. It deliberately stays small: the HTTP client,
rate limiter, robots parsing and corpus already exist.
"""

from __future__ import annotations

import hashlib
import html as html_mod
import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

from .fetch import Ladder
from .robots import RobotsRules
from .urlutil import host_of, normalize

WP_REL = "https://api.w.org/"
JSON_CONTENT_TYPES = ("application/json", "application/problem+json", "application/ld+json")

# Field maps that work out of the box on a WordPress REST collection.
WP_FIELDS: dict[str, str] = {
    "id": "id",
    "title": "title.rendered",
    "url": "link",
    "date": "date",
    "excerpt": "excerpt.rendered",
    "author": "author",
    "categories": "categories",
    "tags": "tags",
}

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")

# Pagination shapes seen in the wild. First match wins, so put the common ones first.
NEXT_KEYS = ("next", "next_page", "nextPage", "next_url", "nextUrl", "next_href")
NEXT_PATHS = ("links.next", "links.next.href", "paging.next", "paging.next.href",
              "meta.next", "meta.pagination.next", "@odata.nextLink")
TOTAL_KEYS = ("total", "total_count", "totalCount", "count", "totalItems", "total_results",
              "x-wp-total")


# --------------------------------------------------------------------- helpers
def strip_html(value: Any) -> str:
    text = html_mod.unescape(TAG_RE.sub(" ", str(value or "")))
    return WS_RE.sub(" ", text).strip()


def render(value: Any) -> str:
    """Scalar -> readable string; dict/list -> compact JSON."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)[:2000]
    if isinstance(value, bool):
        return "true" if value else "false"
    return strip_html(value)


def dig(obj: Any, path: str) -> Any:
    """Resolve a dotted path against nested dicts (and numeric list indices)."""
    cur = obj
    for part in str(path or "").split("."):
        if not part:
            continue
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "", "", "")).rstrip("/")


def json_payload(result: Any) -> Any:
    """Parse a FetchResult body as JSON, or return None."""
    if not result or not getattr(result, "ok", False):
        return None
    text = (getattr(result, "text", "") or "").lstrip()
    content_type = (getattr(result, "content_type", "") or "").lower()
    if "json" not in content_type and not text.startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def find_list(payload: Any, items_path: str = "") -> tuple[str, list]:
    """Locate the record list inside a payload.

    Returns ``(path, items)``. An explicit ``items_path`` wins; otherwise the
    longest list of objects up to three levels deep is taken, which is what every
    wrapper (``data.items``, ``results``, ``payload.records``) looks like.
    """
    if items_path:
        found = dig(payload, items_path)
        return (items_path, found) if isinstance(found, list) else (items_path, [])

    if isinstance(payload, list):
        return "", payload

    best: tuple[str, list] = ("", [])
    for path, value in _walk_lists(payload, "", 0):
        if isinstance(value, list) and _looks_like_records(value) and len(value) > len(best[1]):
            best = (path, value)
    return best


def _walk_lists(node: Any, path: str, depth: int) -> Iterable[tuple[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            if isinstance(value, (list, dict)):
                yield child, value
                if depth < 2:
                    yield from _walk_lists(value, child, depth + 1)


def _looks_like_records(items: list) -> bool:
    if not items:
        return False
    sample = [x for x in items[:5] if isinstance(x, dict)]
    return bool(sample) and len(sample) == len([x for x in items[:5] if isinstance(x, (dict, str))])


def next_url_from(payload: Any, headers: dict[str, str], current: str) -> str:
    """Best-effort 'next page' for a JSON response."""
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

    # RFC 5988: Link: <https://…?page=2>; rel="next"
    link_header = headers.get("link") or ""
    for part in link_header.split(","):
        if 'rel="next"' in part or "rel=next" in part:
            match = re.search(r"<([^>]+)>", part)
            if match:
                return urljoin(current, match.group(1))

    for key in NEXT_KEYS:
        value = headers.get(key)
        if value:
            return urljoin(current, value)

    if isinstance(payload, dict):
        for key in NEXT_KEYS:
            value = payload.get(key)
            if isinstance(value, str) and value:
                return urljoin(current, value)

    for path in NEXT_PATHS:
        value = dig(payload, path)
        if isinstance(value, dict):
            value = value.get("href") or value.get("url")
        if isinstance(value, str) and value:
            return urljoin(current, value)

    # Cursor-based pagination (GraphQL / modern REST APIs).
    cursor = _extract_cursor(payload)
    if cursor:
        return _with_query_param(current, "cursor", cursor)

    return ""


def _extract_cursor(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    page_info = dig(payload, "pageInfo") or dig(payload, "page_info") or dig(payload, "meta.pagination")
    if isinstance(page_info, dict):
        has_next = page_info.get("hasNextPage", page_info.get("has_next_page", True))
        if has_next:
            for key in ("endCursor", "end_cursor", "nextCursor", "next_cursor"):
                val = page_info.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    for key in ("next_cursor", "nextCursor"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _with_query_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    pairs.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs, doseq=True), ""))


def total_from(payload: Any, headers: dict[str, str]) -> int:
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    for key in TOTAL_KEYS:
        raw = headers.get(key)
        if raw and str(raw).isdigit():
            return int(raw)
    for key in TOTAL_KEYS[:-1]:
        value = dig(payload, key) if isinstance(payload, dict) else None
        if isinstance(value, (int, float)):
            return int(value)
    return 0


# ---------------------------------------------------------------- discovery
@dataclass
class Endpoint:
    url: str
    kind: str                  # "wp" | "json" | "feed"
    collection: str = ""
    note: str = ""


def feed_urls_from_html(text: str, base: str) -> list[str]:
    """Discover RSS / Atom <link rel='alternate'> URLs from an HTML page."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"<link\b[^>]+>", text[:200_000], re.I):
        tag = match.group(0)
        if not re.search(r'type=["\']application/(?:rss|atom)\+xml["\']', tag, re.I):
            continue
        href = re.search(r'href=["\']([^"\']+)["\']', tag, re.I)
        if not href:
            continue
        full = urljoin(base, href.group(1).strip())
        if full not in seen:
            seen.add(full)
            found.append(full)
    return found


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child_text(elem: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in elem:
        if _local_tag(child.tag) in wanted:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def parse_feed(text: str, base_url: str) -> list[dict[str, str]]:
    """Parse an RSS 2.0 or Atom 1.0 XML feed into normalized record dicts."""
    raw = (text or "").lstrip()
    if not raw or not raw.startswith("<"):
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []

    root_tag = _local_tag(root.tag)
    records: list[dict[str, str]] = []

    if root_tag in ("rss", "rdf"):
        for item in root.iter():
            if _local_tag(item.tag) != "item":
                continue
            title = strip_html(_child_text(item, "title"))
            link = _child_text(item, "link") or _child_text(item, "guid")
            if link:
                link = urljoin(base_url, link)
            summary = strip_html(_child_text(item, "encoded", "description"))
            pub = _child_text(item, "pubdate", "date")
            author = _child_text(item, "author", "creator")
            if title or link:
                records.append({
                    "title": title,
                    "url": link,
                    "date": pub,
                    "author": author,
                    "excerpt": summary[:2000],
                })
    elif root_tag == "feed":
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = strip_html(_child_text(entry, "title"))
            link = ""
            for child in entry:
                if _local_tag(child.tag) == "link":
                    href = (child.attrib.get("href") or "").strip()
                    rel = (child.attrib.get("rel") or "alternate").strip().lower()
                    if href and (not link or rel == "alternate"):
                        link = urljoin(base_url, href)
                        if rel == "alternate":
                            break
            summary = strip_html(_child_text(entry, "content", "summary"))
            pub = _child_text(entry, "published", "updated")
            author = ""
            for child in entry:
                if _local_tag(child.tag) == "author":
                    author = _child_text(child, "name") or "".join(child.itertext()).strip()
                    if author:
                        break
            if title or link:
                records.append({
                    "title": title,
                    "url": link,
                    "date": pub,
                    "author": author,
                    "excerpt": summary[:2000],
                })

    return records


def wp_root_from_html(text: str, headers: dict[str, str], base: str) -> str:
    """The API root WordPress advertises, if this page is WordPress."""
    if not text:
        return ""
    match = re.search(r'<link[^>]+rel=["\']' + re.escape(WP_REL) + r'["\'][^>]*>', text, re.I)
    if match:
        href = re.search(r'href=["\']([^"\']+)["\']', match.group(0), re.I)
        if href:
            return urljoin(base, href.group(1))
    for part in (headers.get("link") or "").split(","):
        if WP_REL in part:
            found = re.search(r"<([^>]+)>", part)
            if found:
                return urljoin(base, found.group(1))
    if re.search(r"/wp-(?:content|includes)/", text[:200_000], re.I):
        return origin_of(base) + "/wp-json/"
    return ""


def discover(ladder: Ladder, url: str, kind: str = "auto") -> tuple[list[Endpoint], list[dict]]:
    """Candidate API endpoints for a site, cheapest signal first."""
    attempts: list[dict] = []
    url = normalize(url) or url
    origin = origin_of(url)

    # Seed URL is already JSON or an RSS/Atom feed: use it as-is.
    seed = ladder.fetch(url, mode="http", allow_browser=False)
    payload = json_payload(seed)
    feed_items = parse_feed(seed.text, seed.final_url or url) if payload is None else []
    attempts.append({
        "candidate": url,
        "status": seed.status,
        "json": payload is not None,
        "feed": bool(feed_items),
    })
    if payload is not None and not isinstance(payload, (str, int)):
        return [Endpoint(url=url, kind="json", note="seed returned json")], attempts
    if feed_items:
        return [Endpoint(url=url, kind="feed", note="seed returned rss/atom feed")], attempts

    candidates: list[Endpoint] = []

    if kind in ("auto", "wp"):
        wp_root = (wp_root_from_html(seed.text, seed.headers, seed.final_url or url)
                   or origin + "/wp-json/")
        if wp_root:
            for collection in ("posts", "pages"):
                candidates.append(Endpoint(
                    url=f"{wp_root.rstrip('/')}/wp/v2/{collection}",
                    kind="wp", collection=collection,
                ))

    if kind in ("auto", "json"):
        for path in ("/api", "/api/v1", "/json"):
            candidates.append(Endpoint(url=origin + path, kind="json"))

    if kind in ("auto", "feed"):
        discovered_feeds = feed_urls_from_html(seed.text, seed.final_url or url)
        for feed_url in discovered_feeds:
            candidates.append(Endpoint(url=feed_url, kind="feed", note="discovered from html link"))
        for path in ("/feed", "/rss.xml", "/atom.xml", "/feed.xml"):
            cand = origin + path
            if cand not in discovered_feeds:
                candidates.append(Endpoint(url=cand, kind="feed"))

    return candidates, attempts


@dataclass
class Probe:
    ok: bool
    endpoint: Endpoint
    items_path: str = ""
    sample: dict = field(default_factory=dict)
    items: list = field(default_factory=list)
    next_url: str = ""
    total: int = 0
    total_pages: int = 0
    error: str = ""


def probe(ladder: Ladder, endpoint: Endpoint, per_page: int = 1, items_path: str = "") -> Probe:
    """Fetch one page of a candidate and decide whether it is usable."""
    url = endpoint.url
    if endpoint.kind == "wp":
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}per_page={max(1, min(per_page, 100))}&page=1"

    result = ladder.fetch(url, mode="http", allow_browser=False)
    if endpoint.kind == "feed":
        items = parse_feed(result.text, result.final_url or url)
        if not items:
            return Probe(False, endpoint, error=f"not a valid rss/atom feed (http {result.status})")
        return Probe(
            ok=True,
            endpoint=endpoint,
            items_path="feed",
            sample=items[0],
            items=items,
            next_url="",
            total=len(items),
            total_pages=1,
        )

    payload = json_payload(result)
    if payload is None:
        return Probe(False, endpoint, error=f"not json (http {result.status})")

    found_path, items = find_list(payload, items_path)
    if not items:
        # A WP root returns a route table rather than records: reject it here so
        # discovery can fall through to a concrete collection.
        return Probe(False, endpoint, error="no record list in payload")

    headers = {str(k).lower(): str(v) for k, v in (result.headers or {}).items()}
    total_pages = int(headers.get("x-wp-totalpages") or 0)
    next_url = next_url_from(payload, headers, url) or _next_by_page_number(url, headers)
    return Probe(
        ok=True,
        endpoint=endpoint,
        items_path=found_path,
        sample=items[0] if isinstance(items[0], dict) else {"value": items[0]},
        items=items,
        next_url=next_url,
        total=total_from(payload, headers),
        total_pages=total_pages,
    )


# ------------------------------------------------------------------- harvest
@dataclass
class PageResult:
    url: str
    items: list
    next_url: str = ""
    status: int = 0
    error: str = ""


def page_through(
    ladder: Ladder,
    start_url: str,
    *,
    max_pages: int,
    max_items: int,
    per_page: int,
    items_path: str = "",
    delay_s: float = 0.0,
    first: Optional[PageResult] = None,
    is_interrupted: Optional[Any] = None,
) -> tuple[list[PageResult], list[str]]:
    """Follow pagination until the cap, the last page, or a repeat.

    ``first`` lets the caller hand over a page it already fetched (the probe),
    so the first request is never paid for twice.
    """
    pages: list[PageResult] = []
    errors: list[str] = []
    seen: set[str] = set()
    url = start_url
    collected = 0

    if first is not None:
        pages.append(first)
        seen.add(first.url)
        collected += len(first.items)
        url = first.next_url
        if collected >= max_items or not url:
            return pages, errors

    while url and url not in seen and len(pages) < max(1, max_pages):
        if is_interrupted and is_interrupted():
            errors.append("interrupted")
            break
        if delay_s:
            time.sleep(delay_s)
        seen.add(url)

        result = ladder.fetch(url, mode="http", allow_browser=False)
        payload = json_payload(result)
        if payload is None:
            errors.append(f"{url}: not json (http {result.status})")
            break

        found_path, items = find_list(payload, items_path)
        items_path = items_path or found_path
        headers = {str(k).lower(): str(v) for k, v in (result.headers or {}).items()}

        next_url = next_url_from(payload, headers, url)
        if not next_url and items:
            next_url = _next_by_page_number(url, headers)

        pages.append(PageResult(url=url, items=items, next_url=next_url, status=result.status))
        collected += len(items)
        if not items or collected >= max_items:
            break
        url = next_url

    return pages, errors


def _next_by_page_number(url: str, headers: dict[str, str]) -> str:
    """WordPress-style paging: X-WP-TotalPages plus a page= parameter."""
    total_pages = headers.get("x-wp-totalpages")
    if not total_pages or not str(total_pages).isdigit():
        return ""
    parts = urlsplit(url)
    match = re.search(r"(?:^|&)page=(\d+)", parts.query)
    current = int(match.group(1)) if match else 1
    next_page = current + 1
    if next_page > int(total_pages):
        return ""
    query = parts.query
    if match:
        query = re.sub(r"(^|&)page=\d+", rf"\g<1>page={next_page}", query)
    else:
        query = f"{query}&page={next_page}" if query else f"page={next_page}"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


# ------------------------------------------------------------------ mapping
def map_record(record: Any, fields: dict[str, str]) -> dict[str, str]:
    if not isinstance(record, dict):
        return {"value": render(record)}
    mapped = {name: render(dig(record, path)) for name, path in fields.items()}
    return {k: v for k, v in mapped.items() if v}


def auto_fields(sample: dict, limit: int = 12) -> dict[str, str]:
    """Fallback field map: every scalar key on the first record."""
    fields: dict[str, str] = {}
    for key, value in sample.items():
        if isinstance(value, (str, int, float, bool)) and len(fields) < limit:
            fields[key] = key
        elif isinstance(value, dict) and len(fields) < limit:
            for sub, sub_value in value.items():
                if isinstance(sub_value, (str, int, float, bool)) and len(fields) < limit:
                    fields[f"{key}_{sub}"] = f"{key}.{sub}"
    return fields


def record_doc(mapped: dict[str, str], raw: Any, endpoint_url: str, index: int) -> dict[str, Any]:
    """One corpus document per API record."""
    title = mapped.get("title") or mapped.get("name") or mapped.get("headline") or ""
    url = mapped.get("url") or mapped.get("link") or mapped.get("permalink") or ""
    if not url:
        # url_key() drops fragments, so uniqueness has to live in the query.
        ident = mapped.get("id") or mapped.get("slug") or index
        sep = "&" if "?" in endpoint_url else "?"
        url = f"{endpoint_url}{sep}__item={quote(str(ident))}"
    if not title:
        title = f"item {mapped.get('id') or index}"

    lines = []
    for key, value in mapped.items():
        if key in ("title", "url") or not value:
            continue
        lines.append(f"- **{key}**: {value[:500]}")
    markdown = f"# {title}\n\n" + "\n".join(lines)

    digest = hashlib.sha1(
        json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    return {
        "url": url,
        "final_url": url,
        "title": title[:500],
        "description": (mapped.get("excerpt") or "")[:500],
        "markdown": markdown,
        "text": strip_html(markdown),
        "content_hash": digest,
        "method": "api",
        "provenance": "live",
        "status": 200,
        "kind": "api",
        "words": len(strip_html(markdown).split()),
        "links": [],
        "jsonld": [],
    }


# --------------------------------------------------------------------- robots
def robots_allow(ladder: Ladder, url: str, agent: str = "netcrawler") -> tuple[bool, float]:
    """(allowed, crawl_delay) for the URL's host, fetched once per call site."""
    origin = origin_of(url)
    result = ladder.fetch(f"{origin}/robots.txt", mode="http", allow_browser=False)
    if not result.ok:
        return True, 0.0
    rules = RobotsRules.parse(result.text or "")
    return rules.allowed(url, agent), (rules.crawl_delay(agent) or 0.0)
