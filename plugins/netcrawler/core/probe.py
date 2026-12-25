"""Recon primitives for probing a site's edges.

Three things a paywall/API audit keeps needing, and none of them is "fetch a page":

* :func:`probe_matrix` — issue the same request against N URL variants and
  tabulate status / size / type / redirect. A hole, or its absence, becomes
  evidence instead of a guess.
* :func:`harvest` — pull the script bundles a page loads and mine them for API
  paths. The endpoint list *is* the attack surface.
* :func:`decode_jwt` / :func:`crack_hs256` — read the tokens a site hands a
  guest, and check whether the signature is actually worth anything.

Engine level: takes an ``HttpClient`` (or a raw curl_cffi session) and returns
plain dicts. No Hermes imports, no globals.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urljoin, urlsplit

# Quoted path-like strings inside a JS bundle: "/v2/scenes", `/api/x/${id}`.
PATH_RE = re.compile(r"""["'`](/(?:[A-Za-z0-9_\-.]{1,40})(?:/[A-Za-z0-9_\-${}.:]{0,40}){1,6})["'`]""")
# Quoted absolute URLs inside a JS bundle.
ABS_RE = re.compile(r"""["'`](https?://[^"'`\s<>]{8,200})["'`]""")
SCRIPT_RE = re.compile(r"""<script[^>]+src=["']([^"']+)["']""", re.I)
# A path is "api-ish" when it smells like an endpoint rather than a route.
API_HINTS = ("/v1/", "/v2/", "/v3/", "/api/", "/graphql", "/rest/", "/ajax", "/rpc")
NOISE_SUFFIXES = (".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif",
                  ".woff", ".woff2", ".ico", ".map", ".mp4", ".m3u8", ".json")


# ------------------------------------------------------------------ variants
def _looks_like_file(url: str) -> bool:
    last = urlsplit(url).path.rsplit("/", 1)[-1]
    return "." in last


def build_variants(
    base: str,
    paths: Optional[Iterable[str]] = None,
    template: Optional[str] = None,
    values: Optional[Iterable[str]] = None,
) -> list[str]:
    """Expand a base URL plus either literal paths or a ``{value}`` template.

    ``base`` may be a directory URL, a file URL (its directory is used), or a
    full template itself. Absolute entries in ``paths`` are kept as-is.
    """
    base = (base or "").strip()
    out: list[str] = []

    if template and values:
        for value in values:
            out.append(template.replace("{value}", str(value)).replace("{0}", str(value)))
        return _dedupe(out)

    root = base
    if base and _looks_like_file(base):
        root = base.rsplit("/", 1)[0]

    for path in paths or []:
        path = str(path).strip()
        if not path:
            continue
        if path.startswith(("http://", "https://")):
            out.append(path)
        elif not root:
            out.append(path)
        else:
            out.append(root.rstrip("/") + "/" + path.lstrip("/"))
    return _dedupe(out)


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


# ------------------------------------------------------------------- matrix
def _read_head(response: Any, limit: int) -> tuple[int, bytes]:
    """Read at most ``limit`` bytes from a streaming response."""
    buf = bytearray()
    try:
        for chunk in response.iter_content(2048):
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) >= limit:
                break
    except Exception:
        pass
    return len(buf), bytes(buf[:limit])


_UNRANGED_MAX_BYTES = 65536


def probe_matrix(
    client: Any,
    urls: Iterable[str],
    *,
    headers: Optional[dict[str, str]] = None,
    referer: str = "",
    range_bytes: int = 1024,
    follow: bool = True,
    method: str = "GET",
    concurrency: int = 6,
    is_interrupted: Optional[Callable[[], bool]] = None,
) -> list[dict[str, Any]]:
    """Fetch each URL with a ranged GET (or HEAD) and return one row per variant.

    A ranged GET is what makes this safe to point at media: a 1 KB slice tells
    you 206 vs 404 vs 403 without pulling a gigabyte. Servers that ignore
    ``Range`` (or calls with ``range_bytes=0``) are capped client-side so a large
    file cannot blow memory.
    """
    url_list = list(urls)
    if not url_list:
        return []
    verb = "HEAD" if str(method or "GET").upper() == "HEAD" else "GET"
    send_headers = dict(headers or {})
    if referer:
        send_headers.setdefault("Referer", referer)
    if verb == "GET" and range_bytes > 0:
        send_headers.setdefault("Range", f"bytes=0-{max(0, range_bytes - 1)}")
    read_cap = max(1, range_bytes) if range_bytes > 0 else _UNRANGED_MAX_BYTES

    def _probe_one(url: str) -> dict[str, Any]:
        if is_interrupted and is_interrupted():
            return {"url": url, "status": 0, "error": "interrupted"}
        row: dict[str, Any] = {"url": url}
        try:
            session = getattr(client, "session", client)
            if verb == "HEAD":
                response = session.head(url, headers=send_headers, allow_redirects=follow)
                read, head = 0, b""
            else:
                response = session.get(url, headers=send_headers, stream=True, allow_redirects=follow)
                read, head = _read_head(response, read_cap)
            resp_headers = {str(k).lower(): str(v) for k, v in dict(response.headers or {}).items()}
            try:
                response.close()
            except Exception:
                pass
            row.update({
                "status": int(getattr(response, "status_code", 0) or 0),
                "bytes": read,
                "content_type": resp_headers.get("content-type", ""),
                "content_range": resp_headers.get("content-range", ""),
                "length": resp_headers.get("content-length", ""),
                "final_url": str(getattr(response, "url", url) or url),
                "sniff": _sniff(head, resp_headers.get("content-type", "")),
            })
            if row["final_url"] != url:
                row["redirected"] = True
        except Exception as exc:  # noqa: BLE001 - one bad variant must not kill the matrix
            row.update({"status": 0, "error": f"{type(exc).__name__}: {exc}"})
        return row

    workers = max(1, min(int(concurrency or 1), len(url_list), 8))
    if workers == 1:
        return [_probe_one(u) for u in url_list]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_probe_one, url_list))


def _sniff(head: bytes, content_type: str) -> str:
    if not head:
        return ""
    if "json" in content_type or head[:1] in (b"{", b"["):
        try:
            text = head.decode("utf-8", "replace")
            return text[:120]
        except Exception:
            return ""
    if "text" in content_type or "html" in content_type:
        return head.decode("utf-8", "replace")[:120].replace("\n", " ")
    return f"{len(head)}B binary"


# ---------------------------------------------------------------- harvest
def script_urls(html: str, base_url: str) -> list[str]:
    """Every ``<script src>`` on a page, absolutised and deduped."""
    out = []
    for src in SCRIPT_RE.findall(html or ""):
        src = src.strip()
        if not src or src.startswith("data:"):
            continue
        out.append(urljoin(base_url, src))
    return _dedupe(out)


def mine(text: str) -> dict[str, Any]:
    """Mine one bundle for API-ish paths and absolute URLs."""
    paths = set(PATH_RE.findall(text or ""))
    urls = set(ABS_RE.findall(text or ""))
    api = sorted(
        p for p in paths
        if any(h in p for h in API_HINTS) or re.search(r"/[a-z]+s(/|$)", p)
    )
    files = sorted(p for p in paths if p.lower().endswith(NOISE_SUFFIXES))
    return {
        "paths": sorted(paths),
        "api_paths": [p for p in api if p not in files],
        "urls": sorted(urls),
    }


def harvest(
    client: Any,
    page_url: str,
    *,
    max_scripts: int = 25,
    referer: str = "",
    headers: Optional[dict[str, str]] = None,
    page_html: str = "",
    is_interrupted: Optional[Callable[[], bool]] = None,
) -> dict[str, Any]:
    """Fetch a page (unless ``page_html`` given), then mine its scripts."""
    session = getattr(client, "session", client)
    send_headers = dict(headers or {})
    if referer:
        send_headers.setdefault("Referer", referer)

    html = page_html
    page_status = 0
    if not html:
        try:
            response = session.get(page_url, headers=send_headers)
            page_status = int(getattr(response, "status_code", 0) or 0)
            html = getattr(response, "text", "") or ""
        except Exception as exc:  # noqa: BLE001
            return {"page": page_url, "error": f"{type(exc).__name__}: {exc}", "scripts": []}

    scripts = script_urls(html, page_url)[: max(1, max_scripts)]
    api_paths: set[str] = set()
    all_urls: set[str] = set()
    fetched: list[dict[str, Any]] = []
    for src in scripts:
        if is_interrupted and is_interrupted():
            break
        entry: dict[str, Any] = {"url": src}
        try:
            response = session.get(src, headers=send_headers)
            body = getattr(response, "text", "") or ""
            entry["status"] = int(getattr(response, "status_code", 0) or 0)
            entry["bytes"] = len(body)
            found = mine(body)
            api_paths.update(found["api_paths"])
            all_urls.update(found["urls"])
            entry["api_paths"] = len(found["api_paths"])
        except Exception as exc:  # noqa: BLE001
            entry["error"] = f"{type(exc).__name__}: {exc}"
        fetched.append(entry)

    inline = mine(html)
    api_paths.update(inline["api_paths"])
    all_urls.update(inline["urls"])
    return {
        "page": page_url,
        "page_status": page_status,
        "scripts": fetched,
        "api_paths": sorted(api_paths),
        "urls": sorted(all_urls)[:200],
        "inline_paths": inline["paths"][:50],
    }


# --------------------------------------------------------------------- jwt
def _b64d(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def decode_jwt(token: str) -> dict[str, Any]:
    """Decode a JWT without verifying it. Reports alg, claims and expiry."""
    token = (token or "").strip()
    parts = token.split(".")
    if len(parts) != 3:
        return {"ok": False, "error": f"not a JWT ({len(parts)} segments)"}
    try:
        header = json.loads(_b64d(parts[0]) or b"{}")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"header: {type(exc).__name__}: {exc}"}
    try:
        claims = json.loads(_b64d(parts[1]) or b"{}")
    except Exception:
        claims = {"_raw": _b64d(parts[1]).decode("utf-8", "replace")[:400]}
    try:
        signature = _b64d(parts[2])
    except Exception:
        signature = b""

    out: dict[str, Any] = {
        "ok": True,
        "alg": header.get("alg"),
        "typ": header.get("typ"),
        "header": header,
        "claims": claims,
        "signature_bytes": len(signature),
    }
    exp = claims.get("exp") if isinstance(claims, dict) else None
    if isinstance(exp, (int, float)):
        when = datetime.fromtimestamp(exp, tz=timezone.utc)
        out["exp_utc"] = when.isoformat()
        out["expired"] = when < datetime.now(tz=timezone.utc)
    return out


def crack_hs256(token: str, words: Iterable[str]) -> dict[str, Any]:
    """Test candidate secrets against an HS256 signature.

    A hit means the token is forgeable: you can mint any claims you like for
    that site (instance ids, roles, expiry). A miss only rules out the list.
    """
    parts = (token or "").strip().split(".")
    if len(parts) != 3:
        return {"ok": False, "error": "not a JWT"}
    signing_input = f"{parts[0]}.{parts[1]}".encode()
    try:
        want = _b64d(parts[2])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"signature: {exc}"}
    tried = 0
    for word in words:
        word = str(word)
        if not word:
            continue
        tried += 1
        digest = hmac.new(word.encode(), signing_input, hashlib.sha256).digest()
        if hmac.compare_digest(digest, want):
            return {"ok": True, "secret": word, "tried": tried}
    return {"ok": True, "secret": None, "tried": tried}


def forge_hs256(claims: dict[str, Any], secret: str, header: Optional[dict[str, Any]] = None) -> str:
    """Mint a token with the given claims. Only useful after a :func:`crack_hs256` hit."""
    head = header or {"typ": "JWT", "alg": "HS256"}
    def enc(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    signing_input = f"{enc(head)}.{enc(claims)}"
    sig = hmac.new(secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    return signing_input + "." + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
