"""Tests for API-first ingestion (``core/api.py`` and the ``net_api`` tool).

Offline: a threaded fixture server stands in for a WordPress site and a generic
JSON API. Run from the plugin directory:

    PYTHONPATH= python -m pytest tests -q
"""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT.parent))

from core import api as api_mod  # noqa: E402
from core.config import Settings  # noqa: E402
from core.fetch import Ladder  # noqa: E402

WP_POSTS = [
    {"id": 1, "date": "2026-11-01T10:00:00", "link": "https://example.test/a",
     "title": {"rendered": "Alpha &amp; Omega"}, "excerpt": {"rendered": "<p>First</p>"}},
    {"id": 2, "date": "2026-11-02T10:00:00", "link": "https://example.test/b",
     "title": {"rendered": "Beta"}, "excerpt": {"rendered": "<p>Second</p>"}},
    {"id": 3, "date": "2026-11-03T10:00:00", "link": "https://example.test/c",
     "title": {"rendered": "Gamma"}, "excerpt": {"rendered": "<p>Third</p>"}},
    {"id": 4, "date": "2026-11-04T10:00:00", "link": "https://example.test/d",
     "title": {"rendered": "Delta"}, "excerpt": {"rendered": "<p>Fourth</p>"}},
    {"id": 5, "date": "2026-11-05T10:00:00", "link": "https://example.test/e",
     "title": {"rendered": "Epsilon"}, "excerpt": {"rendered": "<p>Fifth</p>"}},
]

GENERIC_PAGES = {
    1: {"data": {"items": [{"id": "x1", "name": "One"}, {"id": "x2", "name": "Two"}]}, "next": "/api?page=2"},
    2: {"data": {"items": [{"id": "x3", "name": "Three"}]}, "next": None},
}


REQUEST_LOG: list[str] = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        REQUEST_LOG.append(self.path)
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        path = parts.path

        if path == "/":
            html = (
                '<!doctype html><html><head><title>Fixture</title>'
                '<link rel="https://api.w.org/" href="/wp-json/">'
                '<meta name="generator" content="WordPress 6.8">'
                "</head><body>hello</body></html>"
            )
            return self._send(200, html.encode(), "text/html; charset=utf-8")

        if path == "/robots.txt":
            return self._send(200, b"User-agent: *\nAllow: /\nCrawl-delay: 0\n", "text/plain")

        if path == "/wp-json/wp/v2/posts":
            page = int(query.get("page", ["1"])[0])
            per_page = int(query.get("per_page", ["10"])[0])
            start = (page - 1) * per_page
            batch = WP_POSTS[start:start + per_page]
            total_pages = max(1, -(-len(WP_POSTS) // per_page))
            body = json.dumps(batch).encode()
            return self._send(200, body, "application/json", {
                "X-WP-Total": str(len(WP_POSTS)),
                "X-WP-TotalPages": str(total_pages),
            })

        if path == "/api":
            page = int(query.get("page", ["1"])[0])
            payload = GENERIC_PAGES.get(page, {"data": {"items": []}, "next": None})
            return self._send(200, json.dumps(payload).encode(), "application/json")

        if path == "/blocked":
            return self._send(200, json.dumps({"items": [{"id": 1}]}).encode(), "application/json")

        return self._send(404, b"not found", "text/plain")


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()


@pytest.fixture()
def ladder(tmp_path):
    settings = Settings.build(tmp_path, {"request_delay_ms": 0, "respect_robots": True})
    return Ladder(settings)


# ------------------------------------------------------------------- helpers
def test_dig_and_render_handle_wordpress_shapes():
    record = {"title": {"rendered": "Alpha &amp; Omega"}, "id": 7}
    assert api_mod.dig(record, "title.rendered") == "Alpha &amp; Omega"
    assert api_mod.render(api_mod.dig(record, "title.rendered")) == "Alpha & Omega"
    assert api_mod.dig(record, "missing.path") is None


def test_find_list_prefers_the_longest_record_list():
    payload = {"meta": {"tags": ["a", "b", "c"]}, "data": {"items": [{"id": 1}, {"id": 2}]}}
    path, items = api_mod.find_list(payload)
    assert path == "data.items"
    assert len(items) == 2


def test_find_list_respects_an_explicit_path():
    payload = {"rows": [{"id": 1}], "other": [{"id": 2}, {"id": 3}]}
    path, items = api_mod.find_list(payload, "other")
    assert (path, len(items)) == ("other", 2)


def test_next_url_from_link_header_and_fields():
    headers = {"link": '<https://x.test/api?page=2>; rel="next", <https://x.test/api?page=9>; rel="last"'}
    assert api_mod.next_url_from({}, headers, "https://x.test/api") == "https://x.test/api?page=2"
    assert api_mod.next_url_from({"next": "/api?page=3"}, {}, "https://x.test/api") == "https://x.test/api?page=3"
    assert api_mod.next_url_from({"paging": {"next": {"href": "/api?page=4"}}}, {}, "https://x.test/api") == "https://x.test/api?page=4"


def test_wp_page_number_paging_rewrites_the_page_param():
    headers = {"x-wp-totalpages": "3"}
    url = "http://h.test/wp-json/wp/v2/posts?per_page=2&page=1"
    assert api_mod._next_by_page_number(url, headers).endswith("page=2")
    assert api_mod._next_by_page_number(url, {"x-wp-totalpages": "1"}) == ""


def test_auto_fields_flattens_one_level():
    fields = api_mod.auto_fields({"id": 1, "title": {"rendered": "x"}, "tags": [1, 2]})
    assert fields["id"] == "id"
    assert fields["title_rendered"] == "title.rendered"
    assert "tags" not in fields  # lists are not scalar fields


def test_record_doc_is_unique_and_dedupes_by_content():
    mapped = {"id": "1", "title": "Same"}
    a = api_mod.record_doc(mapped, {"id": 1}, "https://h.test/api", 0)
    b = api_mod.record_doc(mapped, {"id": 1}, "https://h.test/api", 1)
    assert a["content_hash"] == b["content_hash"]          # identical payload -> same hash
    assert "__item=1" in a["url"]
    assert a["title"] == "Same"


# --------------------------------------------------------------- integration
def test_discover_finds_wordpress_endpoint(server, ladder):
    candidates, attempts = api_mod.discover(ladder, server + "/")
    urls = [c.url for c in candidates]
    assert any(u.endswith("/wp/v2/posts") for u in urls), urls
    assert attempts


def test_probe_reports_total_pages_and_sample(server, ladder):
    endpoint = api_mod.Endpoint(url=server + "/wp-json/wp/v2/posts", kind="wp", collection="posts")
    result = api_mod.probe(ladder, endpoint, per_page=2)
    assert result.ok, result.error
    assert result.total_pages == 3
    assert "title" in result.sample


def test_page_through_follows_wordpress_pagination(server, ladder):
    start = f"{server}/wp-json/wp/v2/posts?per_page=2&page=1"
    pages, errors = api_mod.page_through(
        ladder, start, max_pages=5, max_items=100, per_page=2, delay_s=0
    )
    assert not errors
    assert len(pages) == 3                       # 5 records / 2 per page
    assert sum(len(p.items) for p in pages) == 5


def test_page_through_follows_a_json_next_field(server, ladder):
    pages, errors = api_mod.page_through(
        ladder, server + "/api", max_pages=5, max_items=100, per_page=10, delay_s=0
    )
    assert not errors
    assert [len(p.items) for p in pages] == [2, 1]


def test_robots_gate_returns_allow_and_delay(server, ladder):
    allowed, delay = api_mod.robots_allow(ladder, server + "/api")
    assert allowed is True
    assert delay == 0.0


# -------------------------------------------------------------------- tool
def test_net_api_handler_end_to_end(server):
    from hermes_sdk.testing import FakeServices, TestHost

    netcrawler = pytest.importorskip("netcrawler")
    services = FakeServices(settings={"request_delay_ms": 0})
    REQUEST_LOG.clear()

    with TestHost(netcrawler.plugin, services=services) as host:
        raw = host.call_tool("net_api", {"url": server + "/", "max_pages": 3, "per_page": 2, "max_items": 10})
        payload = json.loads(raw)
        assert payload["ok"], payload
        assert payload["kind"] == "wp"
        assert payload["records"] == 5
        assert payload["stored"] == 5
        assert payload["items_path"] == ""
        assert "title" in payload["fields"]
        assert payload["sample"][0]["title"] == "Alpha & Omega"
        # The probe page is reused as page 1: 3 pages of data, but page 1 is fetched once.
        post_calls = [p for p in REQUEST_LOG if p.startswith("/wp-json/wp/v2/posts")]
        assert len(post_calls) == 3, post_calls
