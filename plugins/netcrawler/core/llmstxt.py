"""Parser and discovery for ``/llms.txt`` (https://llmstxt.org/).

Technical documentation and API portals increasingly publish ``/llms.txt`` as a
curated Markdown map pointing straight to high-value, low-noise ``.md`` or docs
pages. Seeding a crawl from ``/llms.txt`` avoids burning page budget on nav/tag
archives and surfaces the site's cleanest pages first.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from .sitemap import origin
from .urlutil import normalize

logger = logging.getLogger("netcrawler.llmstxt")

_LINK_RE = re.compile(r"^\s*[-*]\s+\[([^\]]+)\]\(([^)\s]+)\)(?:\s*:\s*(.*))?$")
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")


@dataclass
class LlmsTxt:
    url: str
    title: str = ""
    summary: str = ""
    links: list[dict[str, str]] = field(default_factory=list)
    full_url: str = ""


def looks_like_llms_txt(text: str, content_type: str = "") -> bool:
    """Reject HTML soft-404 pages masquerading as /llms.txt."""
    if not text or len(text) < 12:
        return False
    ct = (content_type or "").lower()
    if "text/html" in ct or "application/xhtml" in ct:
        return False
    head = text.lstrip()[:300].lower()
    if head.startswith(("<!doctype", "<html", "<head", "<body", "<?xml")):
        return False
    # Must contain at least one markdown heading or markdown link.
    return bool(re.search(r"(?m)^#\s+\S", text) or re.search(r"\[[^\]]+\]\(https?://", text))


def parse_llms_txt(text: str, base_url: str) -> LlmsTxt:
    """Extract title, summary, and curated doc links from an llms.txt document."""
    out = LlmsTxt(url=base_url)
    section = ""
    summary_lines: list[str] = []
    seen: set[str] = set()

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            hashes, heading = hm.group(1), hm.group(2).strip()
            if len(hashes) == 1 and not out.title:
                out.title = heading
            else:
                section = heading
            continue
        if line.startswith(">") and not out.links:
            summary_lines.append(line.lstrip("> ").strip())
            continue
        lm = _LINK_RE.match(raw)
        if lm:
            label = lm.group(1).strip()
            href = urljoin(base_url, lm.group(2).strip())
            norm = normalize(href)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            desc = (lm.group(3) or "").strip()
            if norm.lower().endswith("/llms-full.txt"):
                out.full_url = norm
            out.links.append({
                "title": label,
                "url": norm,
                "description": desc,
                "section": section,
            })

    out.summary = " ".join(summary_lines).strip()
    return out


def discover_llms_txt(ladder: Any, seed_url: str) -> LlmsTxt | None:
    """Probe ``{origin}/llms.txt`` once over plain HTTP; return None if absent."""
    base = origin(seed_url)
    if not base:
        return None
    target = f"{base}/llms.txt"
    try:
        res = ladder.fetch(target, mode="http", allow_browser=False)
    except Exception as exc:
        logger.debug("llms.txt probe failed for %s: %s", target, exc)
        return None
    if not res.ok or not looks_like_llms_txt(res.text or "", res.content_type or ""):
        return None
    parsed = parse_llms_txt(res.text or "", res.final_url or target)
    return parsed if parsed.links else None
