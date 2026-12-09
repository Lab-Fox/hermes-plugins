"""Tests for the recon primitives in ``core/probe.py``.

Offline: no network. Run from the plugin directory:

    PYTHONPATH= python -m pytest tests -q
"""

from __future__ import annotations

import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT.parent))

from core import probe as probe_mod  # noqa: E402


# ------------------------------------------------------------------ variants
def test_variants_join_relative_paths():
    urls = probe_mod.build_variants(
        "https://cdn.example/a/b/mediabook/mediabook_720p.mp4",
        paths=["mediabook_1080p.mp4", "/scene/scene_1080p.mp4"],
    )
    assert urls == [
        "https://cdn.example/a/b/mediabook/mediabook_1080p.mp4",
        "https://cdn.example/a/b/mediabook/scene/scene_1080p.mp4",
    ]


def test_variants_keep_absolute_and_dedupe():
    urls = probe_mod.build_variants(
        "https://example.test/dir/",
        paths=["x", "x", "https://other.test/y"],
    )
    assert urls == ["https://example.test/dir/x", "https://other.test/y"]


def test_variants_template_expansion():
    urls = probe_mod.build_variants(
        "", template="https://api.test/v2/scenes/{value}", values=["1", "2"]
    )
    assert urls == ["https://api.test/v2/scenes/1", "https://api.test/v2/scenes/2"]


# --------------------------------------------------------------------- mine
def test_mine_finds_api_paths_not_assets():
    js = (
        'fetch("/v2/scenes/"+id); x="/assets/app.js"; y=`/v1/self/lists/${e}/items`;'
        'z="/api/health"; w="https://cdn.test/a/b.css";'
    )
    found = probe_mod.mine(js)
    assert "/v2/scenes/" in found["api_paths"]
    assert "/api/health" in found["api_paths"]
    assert "/v1/self/lists/${e}/items" in found["api_paths"]
    assert "/assets/app.js" not in found["api_paths"]
    assert "https://cdn.test/a/b.css" in found["urls"]


def test_script_urls_absolutised():
    html = '<script src="/a.js"></script><script src="https://cdn.test/b.js"></script><script>inline()</script>'
    urls = probe_mod.script_urls(html, "https://example.test/page")
    assert urls == ["https://example.test/a.js", "https://cdn.test/b.js"]


# ---------------------------------------------------------------------- jwt
def _token(claims: dict, secret: str = "hunter2") -> str:
    return probe_mod.forge_hs256(claims, secret)


def test_decode_jwt_reads_claims_and_expiry():
    token = _token({"sub": "instance-api", "exp": 4102444800, "type": "tour"})
    decoded = probe_mod.decode_jwt(token)
    assert decoded["ok"] is True
    assert decoded["alg"] == "HS256"
    assert decoded["claims"]["type"] == "tour"
    assert decoded["expired"] is False
    assert decoded["signature_bytes"] == 32


def test_decode_jwt_rejects_non_jwt():
    assert probe_mod.decode_jwt("not-a-token")["ok"] is False


def test_crack_hs256_hit_and_miss():
    token = _token({"a": 1}, secret="p1content")
    assert probe_mod.crack_hs256(token, ["nope", "p1content"])["secret"] == "p1content"
    assert probe_mod.crack_hs256(token, ["nope"])["secret"] is None


def test_forged_token_round_trips():
    token = probe_mod.forge_hs256({"type": "member"}, "s3cret")
    assert probe_mod.decode_jwt(token)["claims"]["type"] == "member"
    assert probe_mod.crack_hs256(token, ["s3cret"])["secret"] == "s3cret"
