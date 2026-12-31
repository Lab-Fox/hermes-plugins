"""Behaviour of the Session Context backend, against a real store in a throwaway Hermes home.

Run with Hermes's own Python, from a folder outside the Hermes home:
    python -m unittest discover -s <plugin>/tests

Ported from session-context 1.0. The assertions are the same; the fixture is now written through the storage
interface, because ``hermes_state.SessionDB`` no longer has ``update_token_counts`` (see
dashboard/plugin_api.py). One test was added: the routes running on their own store handle, without the test
handing them one.
"""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Set before any Hermes module is imported, unconditionally: the routes open whatever store profile_scope()
# names, and a test run must never touch the real one, even if the caller forgot to set HERMES_HOME.
_HOME = Path(tempfile.mkdtemp(prefix="desktop-extras-test-"))
os.environ["HERMES_HOME"] = str(_HOME)
os.environ.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")


def _hermes_source() -> Path:
    """The Hermes source tree. The plugin is built in a staging folder and then moved into
    <hermes home>/plugins/, so look upward for a sibling ``hermes-agent`` rather than hard-coding a depth;
    HERMES_AGENT_SRC overrides both."""
    if os.environ.get("HERMES_AGENT_SRC"):
        return Path(os.environ["HERMES_AGENT_SRC"])
    for parent in Path(__file__).resolve().parents:
        if (parent / "hermes-agent" / "persistence_assembly.py").exists():
            return parent / "hermes-agent"
    raise RuntimeError("Hermes source not found: set HERMES_AGENT_SRC to the hermes-agent folder")


sys.path.insert(0, str(_hermes_source()))

_spec = importlib.util.spec_from_file_location(
    "desktop_extras_api", Path(__file__).resolve().parent.parent / "dashboard" / "plugin_api.py")
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)

from fastapi import HTTPException  # noqa: E402
from persistence.conversation.messages import NewMessage  # noqa: E402
from persistence.conversation.sessions import NewSession  # noqa: E402
from persistence.conversation.usage import BillingRoute, TokenCounts, UsageDelta  # noqa: E402
from persistence_assembly import close_all_stores, open_persistence, profile_scope  # noqa: E402

PREFIX = "/api/plugins/desktop-extras"


class SummaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._prev_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(_HOME)
        cls.store = open_persistence(profile_scope(home=_HOME), eager=True)
        cls.store.sessions.create(NewSession(session_id="s1", source="desktop", model="deepseek-flash",
                                             system_prompt="You are a test."))
        cls.store.messages.append("s1", NewMessage(role="user", content="hello"))
        cls.store.messages.append("s1", NewMessage(role="assistant", content="hi there", reasoning="thinking"))
        cls.store.messages.append("s1", NewMessage(role="tool", content="result", tool_name="terminal"))
        cls.store.messages.append("s1", NewMessage(role="assistant", content="done"))
        # The old fixture's update_token_counts(...): one accounted delta on the main loop's route.
        cls.store.usage.queue_usage("s1", UsageDelta(
            tokens=TokenCounts(input_tokens=260, output_tokens=296, cache_read_tokens=125411, reasoning_tokens=7),
            api_call_count=2, estimated_cost_usd=0.09,
            route=BillingRoute(model="deepseek-flash", billing_provider="nanogpt")))
        assert cls.store.usage.flush_usage(), "usage queue did not drain"

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        close_all_stores()
        if cls._prev_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = cls._prev_home

    def test_totals_add_cached_tokens_to_input_and_output(self):
        summary = api.build_summary(self.store, "s1")
        self.assertEqual(summary["tokens"], {"input": 260, "output": 296, "reasoning": 7, "cache_read": 125411,
                                             "cache_write": 0, "total": 125967})
        self.assertAlmostEqual(summary["cost"]["usd"], 0.09)
        self.assertEqual(summary["api_calls"], 2)

    def test_counts_and_identity(self):
        summary = api.build_summary(self.store, "s1")
        self.assertEqual(summary["counts"], {"total": 4, "user": 1, "assistant": 2, "tool": 1})
        self.assertEqual(summary["session"]["model"], "deepseek-flash")
        self.assertEqual(summary["session"]["provider"], "nanogpt")
        self.assertEqual(summary["system_prompt"], "You are a test.")
        self.assertIsNotNone(summary["session"]["created_at"])

    def test_message_list_carries_no_text_until_asked(self):
        summary = api.build_summary(self.store, "s1")
        self.assertNotIn("content", summary["messages"][0])
        self.assertEqual([m["role"] for m in summary["messages"]], ["user", "assistant", "tool", "assistant"])
        second = summary["messages"][1]["id"]
        detail = api.message_detail(self.store, "s1", second)
        self.assertEqual((detail["content"], detail["reasoning"]), ("hi there", "thinking"))

    def test_per_model_rows(self):
        models = api.build_summary(self.store, "s1")["models"]
        self.assertEqual([(m["model"], m["calls"], m["tokens"]["cache_read"]) for m in models],
                         [("deepseek-flash", 2, 125411)])

    def test_routes_answer_over_http(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(api.router, prefix=PREFIX)
        original, api._with_store = api._with_store, lambda fn, *args: fn(self.store, *args)
        try:
            client = TestClient(app)
            ok = client.get(f"{PREFIX}/session", params={"id": "s1"})
            self.assertEqual((ok.status_code, ok.json()["tokens"]["total"]), (200, 125967))
            first = ok.json()["messages"][0]["id"]
            detail = client.get(f"{PREFIX}/message", params={"session": "s1", "id": first})
            self.assertEqual((detail.status_code, detail.json()["content"]), (200, "hello"))
            self.assertEqual(client.get(f"{PREFIX}/session", params={"id": "nope"}).status_code, 404)
        finally:
            api._with_store = original

    def test_routes_open_their_own_read_only_store(self):
        # No stand-in here: the route resolves the profile from HERMES_HOME (the throwaway home above) and
        # opens its own reader beside the test's writer handle.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(api.router, prefix=PREFIX)
        client = TestClient(app)
        ok = client.get(f"{PREFIX}/session", params={"id": "s1"})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["models"][0]["model"], "deepseek-flash")
        self.assertEqual(client.get(f"{PREFIX}/session", params={"id": "nope"}).status_code, 404)

    def test_unknown_session_and_message_are_404(self):
        with self.assertRaises(HTTPException) as ctx:
            api.build_summary(self.store, "nope")
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException):
            api.message_detail(self.store, "s1", 999999)


if __name__ == "__main__":
    sys.exit(unittest.main())
