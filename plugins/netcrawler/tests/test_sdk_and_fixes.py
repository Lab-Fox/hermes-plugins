"""Tests for NetCrawler v2.0.0 core bug fixes and Hermes v1.1.1 SDK integration."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT.parent))

from core import api as api_mod  # noqa: E402
from core import filters, jobs, pack, probe, search, selectors  # noqa: E402
from core.config import Settings  # noqa: E402
from core.extract import extract_document, relevance_terms  # noqa: E402
from core.fetch import Ladder  # noqa: E402
from core.httpfetch import FetchResult, HttpClient  # noqa: E402
from core.store import Corpus  # noqa: E402


# ----------------------------------------------------------- core bug fixes
def test_extract_preserves_jsonld_when_plain_text_fallback_runs():
    short_html = (
        '<!doctype html><html><head><title>Short</title>'
        '<script type="application/ld+json">{"@type":"Product","name":"Bolt"}</script>'
        "</head><body><p>Tiny text.</p></body></html>"
    )
    res = FetchResult(
        url="https://example.test/p",
        final_url="https://example.test/p",
        status=200,
        ok=True,
        text=short_html,
        content=short_html.encode(),
        content_type="text/html",
    )
    doc = extract_document(res)
    assert doc["jsonld"] == [{"@type": "Product", "name": "Bolt"}]
    assert "Tiny text." in doc["text"]


def test_relevance_terms_tracks_topical_novelty_not_only_query_words():
    doc1 = {"text": "Polymesh compaction merges shards using bloom filters and checkpoints."}
    doc2 = {"text": "Polymesh compaction also supports streaming snapshots and write ahead logs."}
    t1 = relevance_terms(doc1, "polymesh compaction")
    t2 = relevance_terms(doc2, "polymesh compaction")
    assert len(t1) > 2
    assert len(t2 - t1) >= 2  # new topical terms keep adaptive crawling alive
    assert relevance_terms({"text": "Unrelated pasta recipe with basil and garlic."}, "polymesh") == set()


def test_selectors_xpath_dict_and_resolve_urls():
    html = '<html><body><div class="card"><a href="/items/42">Item 42</a></div></body></html>'
    spec = {
        "item": "div.card",
        "fields": {
            "label": {"xpath": ".//a"},
            "href": {"selector": "a", "attr": "href"},
        },
    }
    raw = selectors.extract_records(html, spec)
    assert raw == [{"label": "Item 42", "href": "/items/42"}]

    resolved = selectors.extract_records(
        html, spec, base_url="https://shop.example/catalog/", resolve_urls=True
    )
    assert resolved == [{"label": "Item 42", "href": "https://shop.example/items/42"}]


def test_filters_prune_tree_does_not_duplicate_nested_blocks():
    inner = "A detailed paragraph about distributed consensus protocols and state machine replication. " * 3
    html = f"<html><body><section><article><p>{inner}</p></article></section></body></html>"
    md = filters.prune_to_markdown(html)
    assert md.count("distributed consensus protocols") == 3


def test_crawl_dfs_prioritizes_deeper_nodes_first(tmp_path):
    store = Corpus(tmp_path / "corpus.db")
    try:
        settings = Settings.build(tmp_path)
        job = jobs.CrawlJob(store, settings, jobs.CrawlOptions(seed="https://example.test/", strategy="dfs"))
        job.add("https://example.test/a", depth=1)
        job.add("https://example.test/a/deep", depth=3)
        job.add("https://example.test/b", depth=1)
        first = job._pop()
        assert first is not None and first[0].endswith("/a/deep")
    finally:
        store.close()


def test_search_unwrap_yahoo_redirect_and_cooldown_behavior():
    yahoo = "https://r.search.yahoo.com/_ylt=abc/RV=2/RE=123/RO=10/RU=https%3a%2f%2fexample.org%2fdocs/RK=2/RS=xyz"
    assert search._unwrap(yahoo) == "https://example.org/docs"

    class EmptyEngine(search.Engine):
        name = "empty-eng"
        kind = "web"

        def search(self, query, limit, session=None, secret_getter=None):
            return []

    class BlockedEngine(search.Engine):
        name = "blocked-eng"
        kind = "web"

        def search(self, query, limit, session=None, secret_getter=None):
            raise search._EngineBlocked("http 429")

    fed = search.Federation(Settings.build(Path(".")), engines=[EmptyEngine(), BlockedEngine()])
    res = fed.search("obscure query")
    assert res["engines"]["empty-eng"] == 0
    assert "blocked" in str(res["engines"]["blocked-eng"])
    # Empty engine must NOT be placed on cooldown; blocked engine MUST be.
    assert fed._usable(fed.engines[0]) is True
    assert fed._usable(fed.engines[1]) is False


def test_search_news_vertical_only_queries_news_engines():
    called: list[str] = []

    class WebEng(search.Engine):
        name = "web-eng"
        kind = "web"

        def search(self, query, limit, session=None, secret_getter=None):
            called.append(self.name)
            return [search.Hit("Web", "https://web.example/1", engine=self.name, rank=1)]

    class NewsEng(search.Engine):
        name = "news-eng"
        kind = "news"

        def search(self, query, limit, session=None, secret_getter=None):
            called.append(self.name)
            return [search.Hit("News", "https://news.example/1", engine=self.name, rank=1, kind="news")]

    fed = search.Federation(Settings.build(Path(".")), engines=[WebEng(), NewsEng()])
    res = fed.search("ai releases", vertical="news")
    assert called == ["news-eng"]
    assert res["results"][0]["url"] == "https://news.example/1"


def test_corpus_delete_prune_recounts_sites_and_configure_conn(tmp_path):
    configured = []

    def hook(conn):
        configured.append(True)
        conn.execute("PRAGMA journal_mode=WAL")

    store = Corpus(tmp_path / "corpus.db", configure_conn=hook)
    try:
        for i, host in enumerate(("a.example", "b.example", "b.example")):
            store.upsert_doc({
                "url": f"https://{host}/p{i}",
                "final_url": f"https://{host}/p{i}",
                "title": f"Doc {i}",
                "text": f"body {i}",
                "markdown": f"body {i}",
                "words": 2,
                "content_hash": f"h{i}",
                "simhash": i + 1,
            })
        assert configured
        assert store.delete_site("b.example") == 2
        sites = store.list_sites()
        assert len(sites) == 1 and sites[0]["host"] == "a.example"
        assert store.delete_doc(url="https://a.example/p0") == 1
        assert store.list_sites() == []
        store.optimize()
    finally:
        store.close()


def test_api_cursor_pagination_and_explicit_items_path():
    payload = {
        "wrapper": {"deep": {"entries": [{"id": 1, "name": "One"}]}},
        "pageInfo": {"hasNextPage": True, "endCursor": "cur_2"},
    }
    path, items = api_mod.find_list(payload, "wrapper.deep.entries")
    assert path == "wrapper.deep.entries" and len(items) == 1
    nxt = api_mod.next_url_from(payload, {}, "https://api.example/list?limit=10")
    assert "cursor=cur_2" in nxt and "limit=10" in nxt


def test_pack_home_prefers_configured_directory(tmp_path):
    fake_pack = tmp_path / "my-pack"
    fake_pack.mkdir()
    for name in ("base_spine.py", "session.py", "repeater.py"):
        (fake_pack / name).write_text("# stub\n", encoding="utf-8")
    ok, reason = pack.available(str(fake_pack))
    assert ok is True and reason == ""
    assert pack.pack_home(str(fake_pack)) == str(fake_pack)


# ----------------------------------------------------------- local fixture server
HIT_COUNT = {"page": 0, "dynamic_ver": 1}


class _FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: bytes, ctype: str):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802
        if self.path == "/item-a":
            return self._send(200, b"hello", "text/plain")
        return self._send(404, b"", "text/plain")

    def do_GET(self):  # noqa: N802
        if self.path == "/page":
            HIT_COUNT["page"] += 1
            html = (
                '<!doctype html><html><head><title>Catalog Page</title></head><body>'
                '<h1>Catalog</h1>'
                '<ul><li class="row"><a href="/item-a">Alpha</a><span>$10</span></li>'
                '<li class="row"><a href="/item-b">Beta</a><span>$20</span></li></ul>'
                "</body></html>"
            )
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if self.path == "/dynamic":
            ver = HIT_COUNT["dynamic_ver"]
            html = (
                f'<!doctype html><html><head><title>Dynamic v{ver}</title></head>'
                f'<body><h1>Version {ver}</h1><p>Content revision number {ver} with unique payload {ver * 111}.</p>'
                f'<a href="/page">Back to catalog</a></body></html>'
            )
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if self.path == "/crawl-root":
            html = (
                '<!doctype html><html><head><title>Crawl Root</title></head><body>'
                '<h1>Root</h1><p>Root page body for resumable crawl test.</p>'
                '<a href="/crawl-p1">Page 1</a><a href="/crawl-p2">Page 2</a>'
                "</body></html>"
            )
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if self.path in ("/crawl-p1", "/crawl-p2"):
            tag = self.path.lstrip("/")
            html = (
                f'<!doctype html><html><head><title>{tag}</title></head><body>'
                f'<h1>{tag}</h1><p>Distinct content for {tag} in resumable frontier test.</p>'
                '<a href="/crawl-root">Home</a></body></html>'
            )
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if self.path == "/item-a":
            return self._send(200, b"alpha body payload", "text/plain")
        if self.path == "/item-b":
            return self._send(404, b"missing", "text/plain")
        return self._send(404, b"not found", "text/plain")


@pytest.fixture(scope="module")
def fixture_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


# ------------------------------------------------------ Hermes SDK TestHost
def test_sdk_plugin_tools_cache_policy_commands_and_provider(fixture_server, tmp_path):
    from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

    import netcrawler
    from netcrawler.provider import make_web_provider

    denied_export = tmp_path / "forbidden-export"
    services = FakeServices(
        settings={"request_delay_ms": 0, "corpus_max_docs": 50},
        policy=FakePolicy(
            blocked_hosts={"blocked.example"},
            denied_writes={str(denied_export.resolve())},
        ),
    )

    HIT_COUNT["page"] = 0
    with TestHost(netcrawler.plugin, services=services) as host:
        # 1. Policy check blocks disallowed host on net_fetch, net_crawl, net_probe.
        blocked_fetch = json.loads(host.call_tool("net_fetch", {"url": "https://blocked.example/secret"}))
        assert blocked_fetch["ok"] is False
        assert blocked_fetch["error"]["code"] == "policy_denied"

        blocked_crawl = json.loads(host.call_tool("net_crawl", {"url": "https://blocked.example/"}))
        assert blocked_crawl["ok"] is False
        assert blocked_crawl["error"]["code"] == "policy_denied"

        # 2. Invalid regex rejected cleanly on net_crawl.
        bad_re = json.loads(host.call_tool("net_crawl", {"url": fixture_server + "/page", "include": "[unclosed"}))
        assert bad_re["ok"] is False
        assert bad_re["error"]["code"] == "bad_regex"

        # 3. net_fetch caches HTML -> net_extract reuses it without re-fetching!
        fetched = json.loads(host.call_tool("net_fetch", {"url": fixture_server + "/page", "mode": "http"}))
        assert fetched["ok"] is True
        assert "Catalog" in fetched["title"]
        assert HIT_COUNT["page"] == 1

        extracted = json.loads(host.call_tool("net_extract", {
            "url": fixture_server + "/page",
            "spec": {"item": "li.row", "fields": {"name": "a", "href": {"selector": "a", "attr": "href"}}},
            "resolve_urls": True,
        }))
        assert extracted["ok"] is True
        assert extracted["cached"] is True
        assert HIT_COUNT["page"] == 1
        assert extracted["records"][0]["href"] == fixture_server + "/item-a"

        # 4. net_probe HEAD matrix preserves order and counts statuses.
        probed = json.loads(host.call_tool("net_probe", {
            "mode": "matrix",
            "url": fixture_server + "/",
            "paths": ["item-a", "item-b"],
            "method": "HEAD",
        }))
        assert probed["ok"] is True
        assert [r["status"] for r in probed["rows"]] == [200, 404]

        # 5. net_corpus export honors write policy; delete works cleanly.
        denied_exp = json.loads(host.call_tool("net_corpus", {
            "action": "export",
            "path": str(denied_export),
        }))
        assert denied_exp["ok"] is False
        assert denied_exp["error"]["code"] == "policy_denied"

        stats = json.loads(host.call_tool("net_corpus", {"action": "stats"}))
        assert stats["ok"] is True and stats["stats"]["documents"] == 1

        # 6. Slash command & CLI subcommands work cleanly.
        slash_out = host.run_command("netcrawler", "status")
        assert "NetCrawler v2.2.0" in slash_out

        slash_search = host.run_command("netcrawler", "search Catalog")
        assert "Catalog" in slash_search

        cli_out = host.run_command("netcrawler status", ())
        assert "Corpus:" in cli_out

        cli_corpus = host.run_command("netcrawler corpus", ())
        assert "127.0.0.1" in cli_corpus

        # 7. Delete corpus doc via net_corpus action=delete.
        deleted = json.loads(host.call_tool("net_corpus", {"action": "delete", "url": fixture_server + "/page"}))
        assert deleted["ok"] is True and deleted["deleted"] == 1

        # 8. WebSearchProvider extract works against local server and honors blocklist.
        provider = make_web_provider(services.to_services())
        assert provider.name == "netcrawler"
        assert provider.is_available() is True
        ext = provider.extract([fixture_server + "/page", "https://blocked.example/x"])
        assert ext["success"] is True
        assert len(ext["data"]) == 2
        assert "Catalog" in ext["data"][0]["title"]
        assert "error" in ext["data"][1]


def test_v21_batch_fetch_change_detection_link_graph_and_resumable_crawl(fixture_server):
    from hermes_sdk.testing import FakeServices, TestHost
    import netcrawler

    services = FakeServices(settings={"request_delay_ms": 0, "corpus_max_docs": 100})
    with TestHost(netcrawler.plugin, services=services) as host:
        # 1. Batch fetch of multiple URLs in one call
        HIT_COUNT["dynamic_ver"] = 1
        batch = json.loads(host.call_tool("net_fetch", {
            "urls": [fixture_server + "/page", fixture_server + "/dynamic"],
            "mode": "http",
        }))
        assert batch["ok"] is True
        assert batch["batch"] is True
        assert batch["succeeded"] == 2
        assert batch["results"][1]["is_new"] is True
        assert batch["results"][1]["changed"] is False
        h1 = batch["results"][1]["content_hash"]

        # 2. Change detection on re-fetch after content mutates
        HIT_COUNT["dynamic_ver"] = 2
        refetch = json.loads(host.call_tool("net_fetch", {
            "url": fixture_server + "/dynamic",
            "mode": "http",
        }))
        assert refetch["ok"] is True
        assert refetch["is_new"] is False
        assert refetch["changed"] is True
        assert refetch["prev_content_hash"] == h1
        assert refetch["content_hash"] != h1
        assert "diff_summary" in refetch
        assert refetch["diff_summary"]["added_lines"] >= 1
        assert "Version 2" in refetch["diff_summary"]["preview"]

        # 3. Link-graph query (outlinks from /dynamic and backlinks to /page)
        links_dyn = json.loads(host.call_tool("net_corpus", {
            "action": "links",
            "url": fixture_server + "/dynamic",
            "direction": "out",
        }))
        assert links_dyn["ok"] is True
        assert any(l["url"].endswith("/page") for l in links_dyn["outlinks"])

        links_page = json.loads(host.call_tool("net_corpus", {
            "action": "links",
            "url": fixture_server + "/page",
            "direction": "in",
        }))
        assert links_page["ok"] is True
        assert any(l["src_url"].endswith("/dynamic") for l in links_page["inlinks"])

        # 4. Resumable crawl: cap at 1 page first (leaves /crawl-p1 & /crawl-p2 queued in SQLite frontier)
        first = json.loads(host.call_tool("net_crawl", {
            "url": fixture_server + "/crawl-root",
            "max_pages": 1,
            "max_depth": 1,
            "concurrency": 1,
            "use_sitemap": False,
            "respect_robots": False,
            "allow_browser": False,
            "wait_s": 15,
        }))
        assert first["ok"] is True
        assert first["pages"] == 1
        jid = first["job_id"]

        # Resume the same crawl with a higher page cap -> picks up queued children without repeating root
        resumed = json.loads(host.call_tool("net_crawl", {
            "resume_job_id": jid,
            "max_pages": 5,
            "concurrency": 1,
            "wait_s": 15,
        }))
        assert resumed["ok"] is True
        assert resumed["job_id"] == jid
        assert resumed["pages"] >= 2
        # Verify both child pages are now in corpus
        p1 = json.loads(host.call_tool("net_corpus", {"action": "get", "url": fixture_server + "/crawl-p1"}))
        p2 = json.loads(host.call_tool("net_corpus", {"action": "get", "url": fixture_server + "/crawl-p2"}))
        assert p1["ok"] is True and p2["ok"] is True


def test_v22_llmstxt_and_rss_atom_feeds():
    from netcrawler.core import llmstxt

    md = (
        "# Hermes Docs\n"
        "> Fast guide to Hermes.\n\n"
        "## Guides\n"
        "- [SDK](https://docs.example/sdk.md): Plugin SDK guide\n"
        "- [Full](/llms-full.txt): Everything in one file\n"
    )
    assert llmstxt.looks_like_llms_txt(md, "text/markdown") is True
    assert llmstxt.looks_like_llms_txt("<!doctype html><html><body>404</body></html>", "text/html") is False
    parsed = llmstxt.parse_llms_txt(md, "https://docs.example/llms.txt")
    assert parsed.title == "Hermes Docs"
    assert parsed.summary == "Fast guide to Hermes."
    assert len(parsed.links) == 2
    assert parsed.full_url == "https://docs.example/llms-full.txt"

    rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel><title>News</title>
      <item><title>Release 2.2</title><link>https://blog.example/r22</link>
      <description>&lt;p&gt;Big release.&lt;/p&gt;</description><pubDate>Thu, 31 Dec 2026</pubDate></item>
    </channel></rss>"""
    r_items = api_mod.parse_feed(rss, "https://blog.example/feed")
    assert len(r_items) == 1
    assert r_items[0]["title"] == "Release 2.2"
    assert r_items[0]["url"] == "https://blog.example/r22"
    assert "Big release." in r_items[0]["excerpt"]

    atom = """<?xml version="1.0"?>
    <feed xmlns="http://www.w3.org/2005/Atom"><title>Atom</title>
      <entry><title>Atom Post</title><link rel="alternate" href="/posts/1"/>
      <summary>Short summary</summary><updated>2026-12-31T00:00:00Z</updated></entry>
    </feed>"""
    a_items = api_mod.parse_feed(atom, "https://blog.example/atom.xml")
    assert len(a_items) == 1
    assert a_items[0]["url"] == "https://blog.example/posts/1"
    assert a_items[0]["title"] == "Atom Post"

    html_page = '<html><head><link rel="alternate" type="application/atom+xml" href="/atom.xml"></head></html>'
    assert api_mod.feed_urls_from_html(html_page, "https://blog.example/") == ["https://blog.example/atom.xml"]
