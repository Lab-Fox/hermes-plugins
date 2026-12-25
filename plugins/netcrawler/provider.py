"""Keyless WebSearchProvider backed by NetCrawler's federation and escalation ladder.

Allows selecting ``web.backend: netcrawler`` (or ``web.search_backend`` /
``web.extract_backend``) in Hermes config or ``hermes tools``, so built-in
``web_search`` and ``web_extract`` calls can run keyless through NetCrawler.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services
from hermes_sdk.providers import WebSearchProvider, interrupted

from .core.extract import extract_document
from .core.filters import compact
from .core.urlutil import normalize
from .runtime import runtime_for

logger = logging.getLogger("netcrawler.provider")


class NetCrawlerWebSearchProvider(WebSearchProvider):
    """Hermes ``WebSearchProvider`` powered by NetCrawler (zero API keys required)."""

    def __init__(self, services: Services) -> None:
        self._services = services

    @property
    def name(self) -> str:
        return "netcrawler"

    @property
    def display_name(self) -> str:
        return "NetCrawler (Keyless)"

    def is_available(self) -> bool:
        try:
            import curl_cffi  # noqa: F401
            return True
        except ImportError:
            return False

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return True

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "description": "Keyless federated web search & stealth-browser extraction via NetCrawler",
            "requires_api_key": False,
        }

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        rt = runtime_for(self._services)
        try:
            clean_query = (query or "").strip()
            if not clean_query:
                return {"success": False, "error": "empty query"}
            safe_limit = max(1, min(int(limit or 5), 25))
            settings = rt.settings()
            merged = rt.federation(settings).search(clean_query, limit=safe_limit)
            rows = merged.get("results") or []
            if not rows:
                return {
                    "success": False,
                    "error": "all keyless search engines returned empty or were rate-limited",
                }
            return {
                "success": True,
                "data": {
                    "web": [
                        {
                            "title": item.get("title") or item.get("url") or "",
                            "url": item.get("url") or "",
                            "description": item.get("snippet") or "",
                            "position": idx + 1,
                        }
                        for idx, item in enumerate(rows[:safe_limit])
                    ],
                },
            }
        except Exception as exc:
            logger.exception("NetCrawlerWebSearchProvider.search failed")
            return {"success": False, "error": rt.safe_error(exc)}

    def extract(self, urls: list[str], **kwargs: Any) -> dict[str, Any]:
        rt = runtime_for(self._services)
        try:
            settings = rt.settings()
            max_chars = int(kwargs.get("max_chars") or 16000)
            include_raw = bool(kwargs.get("include_raw", False))
            items: list[dict[str, Any]] = []

            with rt.ladder(settings) as ladder:
                for raw_url in urls or []:
                    if interrupted():
                        items.append({"url": str(raw_url), "error": "interrupted"})
                        break
                    url = normalize(str(raw_url or ""))
                    if not url:
                        items.append({"url": str(raw_url), "error": "invalid http(s) url"})
                        continue
                    if denied := rt.check_url(url):
                        items.append({"url": url, "error": denied})
                        continue
                    result = ladder.fetch(url, try_api=True, is_interrupted=interrupted)
                    if not result.ok:
                        items.append({
                            "url": url,
                            "error": rt.safe_error(result.error or result.blocked or "fetch failed", url),
                        })
                        continue
                    if result.is_html and result.text:
                        rt.cache_html(url, result.text)
                    doc = extract_document(result)
                    try:
                        rt.corpus().upsert_doc(doc)
                    except Exception:
                        pass
                    content = compact(doc.get("markdown") or doc.get("text") or "", max_chars)
                    entry: dict[str, Any] = {
                        "url": doc.get("final_url") or url,
                        "title": doc.get("title") or "",
                        "content": content,
                        "raw_content": result.text[:max_chars] if include_raw else content,
                        "metadata": {
                            "method": doc.get("method"),
                            "provenance": doc.get("provenance"),
                            "words": doc.get("words"),
                            "lang": doc.get("lang"),
                        },
                    }
                    items.append(entry)

            return {"success": True, "data": items}
        except Exception as exc:
            logger.exception("NetCrawlerWebSearchProvider.extract failed")
            return {"success": False, "error": rt.safe_error(exc)}


def make_web_provider(services: Services) -> NetCrawlerWebSearchProvider:
    return NetCrawlerWebSearchProvider(services)
