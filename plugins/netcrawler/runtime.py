"""Per-activation runtime coordinator for NetCrawler (Hermes SDK).

Holds the active profile's ``Services`` handle, reads settings fresh on each call
so live config changes take effect immediately, manages the profile-scoped SQLite
corpus (with Hermes' safe journal-mode configuration), caches recent fetched HTML
so ``net_fetch`` followed by ``net_extract`` avoids a redundant request, and
disposes all connections and running crawls cleanly on plugin unload.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

from hermes_sdk import Services
from hermes_sdk.services import configure_sqlite

from .core import jobs as crawl_jobs
from .core.config import Settings
from .core.fetch import Ladder
from .core.search import Federation
from .core.store import Corpus
from .core.urlutil import url_key

logger = logging.getLogger("netcrawler.runtime")

_SETTING_KEYS = (
    "browser_channel",
    "headless",
    "max_pages",
    "max_depth",
    "concurrency",
    "request_delay_ms",
    "respect_robots",
    "archive_fallback",
    "timeout_s",
    "corpus_max_docs",
    "proxy",
    "pack_home",
)

_HTML_CACHE_MAX = 64

# Thread-local re-entry guard so NetCrawler's web_search voter never recurses
# into NetCrawlerWebSearchProvider when NetCrawler is also selected as web.backend.
_DISPATCH_LOCAL = threading.local()


def in_web_search_dispatch() -> bool:
    return bool(getattr(_DISPATCH_LOCAL, "active", False))


def set_web_search_dispatch(active: bool) -> None:
    _DISPATCH_LOCAL.active = active


class NetCrawlerRuntime:
    """Profile-scoped runtime created by ``@plugin.setup`` or lazily from ``Services``."""

    def __init__(self, services: Services) -> None:
        self.services = services
        self._lock = threading.RLock()
        self._corpus: Optional[Corpus] = None
        self._corpus_path: Optional[Path] = None
        self._federation: Optional[Federation] = None
        self._federation_sig: tuple[Any, ...] = ()
        self._html_cache: OrderedDict[str, str] = OrderedDict()

    # ---------------------------------------------------------------- settings
    def _read_settings_map(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for key in _SETTING_KEYS:
            try:
                val = self.services.settings.get(key, None)
            except Exception:
                continue
            if val is not None:
                values[key] = val
        return values

    def settings(self, **overrides: Any) -> Settings:
        """Build fresh Settings from the active profile's live plugin config."""
        data_dir = Path(self.services.data_dir)
        cfg = Settings.build(data_dir, self._read_settings_map(), overrides=overrides or None)
        try:
            cfg.ensure_dirs()
        except OSError as exc:
            logger.warning("could not create netcrawler data dir: %s", exc)
        return cfg

    # ------------------------------------------------------------------ corpus
    def corpus(self) -> Corpus:
        with self._lock:
            target = self.settings().corpus_path
            if self._corpus is not None and self._corpus_path == target:
                return self._corpus
            if self._corpus is not None:
                self._corpus.close()

            def _configure(conn: Any) -> None:
                configure_sqlite(conn, label="netcrawler/corpus.db")

            self._corpus = Corpus(target, configure_conn=_configure)
            self._corpus_path = target
            return self._corpus

    # -------------------------------------------------------------- federation
    def _secret(self, name: str) -> Optional[str]:
        try:
            return self.services.secrets.get(name)
        except Exception:
            return None

    def federation(self, settings: Optional[Settings] = None) -> Federation:
        cfg = settings or self.settings()
        sig = (cfg.proxy, cfg.timeout_s, cfg.user_agent)
        with self._lock:
            if self._federation is None or self._federation_sig != sig:
                self._federation = Federation(cfg, secret_getter=self._secret)
                self._federation_sig = sig
            return self._federation

    # ------------------------------------------------------------------ ladder
    def ladder(self, settings: Optional[Settings] = None, *, enable_browser: bool = True) -> Ladder:
        cfg = settings or self.settings()
        corp = self.corpus()
        return Ladder(
            cfg,
            clearances=corp.all_host_cookies(),
            on_clearance=lambda host, cookies: corp.set_host_cookies(host, cookies),
            enable_browser=enable_browser,
        )

    # -------------------------------------------------------------- html cache
    def cache_html(self, url: str, html: str) -> None:
        key = url_key(url)
        if not key or not html:
            return
        with self._lock:
            self._html_cache[key] = html
            self._html_cache.move_to_end(key)
            while len(self._html_cache) > _HTML_CACHE_MAX:
                self._html_cache.popitem(last=False)

    def get_cached_html(self, url: str) -> str:
        key = url_key(url)
        if not key:
            return ""
        with self._lock:
            html = self._html_cache.get(key, "")
            if html:
                self._html_cache.move_to_end(key)
            return html

    # --------------------------------------------------------- policy & safety
    def check_url(self, url: str) -> Optional[str]:
        """Return a host refusal message if Hermes blocks navigation to *url*, else None."""
        try:
            decision = self.services.policy.check_navigation(url)
        except Exception as exc:
            logger.debug("policy.check_navigation failed for %s: %s", url, exc)
            return None
        if isinstance(decision, dict) and decision.get("error"):
            return str(decision["error"])
        return None

    def check_write(self, path: Path) -> Optional[str]:
        """Return a host refusal message if Hermes blocks writing to *path*, else None."""
        try:
            return self.services.policy.check_write(path.resolve())
        except Exception as exc:
            logger.debug("policy.check_write failed for %s: %s", path, exc)
            return None

    def safe_error(self, exc: BaseException | str, *urls: str, proxy: Optional[str] = None) -> str:
        """Redact secrets and proxy credentials before surfacing an error string."""
        try:
            effective_proxy = proxy if proxy is not None else (self.settings().proxy or None)
            return self.services.redaction.proxy_error(exc, *urls, proxy=effective_proxy)
        except Exception:
            return f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc)

    # ----------------------------------------------------------------- cleanup
    def close(self) -> None:
        crawl_jobs.cancel_all()
        with self._lock:
            self._html_cache.clear()
            if self._corpus is not None:
                self._corpus.close()
                self._corpus = None
                self._corpus_path = None
            self._federation = None
            self._federation_sig = ()


# Active runtime bound by @plugin.setup (cleared on cleanup). A fallback
# keyed by data_dir supports tests or stateless calls when setup didn't run.
_ACTIVE_LOCK = threading.RLock()
_ACTIVE_RUNTIME: Optional[NetCrawlerRuntime] = None


def bind_runtime(services: Services) -> NetCrawlerRuntime:
    global _ACTIVE_RUNTIME
    with _ACTIVE_LOCK:
        if _ACTIVE_RUNTIME is not None:
            _ACTIVE_RUNTIME.close()
        rt = NetCrawlerRuntime(services)
        _ACTIVE_RUNTIME = rt
        return rt


def release_runtime(rt: NetCrawlerRuntime) -> None:
    global _ACTIVE_RUNTIME
    rt.close()
    with _ACTIVE_LOCK:
        if _ACTIVE_RUNTIME is rt:
            _ACTIVE_RUNTIME = None


def runtime_for(services: Services) -> NetCrawlerRuntime:
    """Return the active runtime if it serves the same Services/data_dir, else bind one."""
    with _ACTIVE_LOCK:
        if _ACTIVE_RUNTIME is not None and _ACTIVE_RUNTIME.services is services:
            return _ACTIVE_RUNTIME
        return bind_runtime(services)
