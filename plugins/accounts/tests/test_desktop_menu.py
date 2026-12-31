"""The Desktop key menu backend (``dashboard/plugin_api.py``) now that it holds the paid accounts.

The routes are called as plain functions; Hermes's session database, config
and credential pools are stubbed.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from _support import PLUGINS, StoreCase, keystore

import accounts_nanogpt as nanogpt  # noqa: E402

try:
    import fastapi  # noqa: F401
    import pydantic  # noqa: F401
except Exception:  # pragma: no cover - only without the dashboard extras
    fastapi = None

_API = PLUGINS / "accounts" / "dashboard" / "plugin_api.py"


def _load_api():
    spec = importlib.util.spec_from_file_location("_accounts_plugin_api_under_test", _API)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _ApiCase(StoreCase):
    """Shared setup: one free provider and both paid accounts with keys."""

    def setUp(self):
        super().setUp()
        self.api = _load_api()
        self.session_provider = ""
        self.patch(self.api, "_session_provider", lambda session_id: self.session_provider)
        self.patch(self.api, "_default_provider", lambda: "groq")
        self.patch(self.api, "_pool_state", lambda provider: {})
        self.patch(self.api.commands, "_refresh_catalogs", lambda names: None)
        self.patch(nanogpt, "detect_kind", lambda key: {"sk-sub": "subscription"}.get(key, "paygo"))
        keystore.add_key("groq", "a", "gq-key-a")
        nanogpt.add_account("sub", "sk-sub")
        nanogpt.add_account("paygo", "sk-pay")
        keystore.add_key("opencode", "personal", "oc-personal-key")
        keystore.add_key("opencode", "work", "oc-work-key")

    def provider(self, state, name):
        return next(p for p in state["providers"] if p["name"] == name)


@unittest.skipIf(fastapi is None, "fastapi is not installed")
class DesktopMenuCase(_ApiCase):

    def test_state_lists_paid_accounts_as_manual(self):
        state = self.api.state(session="")
        self.assertEqual([p["name"] for p in state["providers"]], ["groq", "nanogpt", "opencode"])
        self.assertEqual(state["current"], "groq")
        groq, nano, oc = (self.provider(state, n) for n in ("groq", "nanogpt", "opencode"))
        self.assertEqual((groq["manual"], groq["auto"]), (False, True))
        self.assertEqual((nano["manual"], nano["auto"], nano["label"]), (True, False, "NanoGPT"))
        self.assertEqual((oc["manual"], oc["auto"], oc["using"]), (True, False, "personal"))
        self.assertEqual({k["label"]: k["kind"] for k in nano["keys"]},
                         {"sub": "subscription only", "paygo": "pay as you go"})
        self.assertNotIn("sk-sub", repr(state))

    def test_opencode_sessions_map_to_the_shared_account(self):
        self.session_provider = "opencode-go"
        self.assertEqual(self.api.state(session="abc")["current"], "opencode")

    def test_switching_a_manual_provider_keeps_auto_off(self):
        result = self.api.use(self.api.UseBody(provider="nanogpt", label="paygo"))
        self.assertIn("nanogpt now starts with key 'paygo'", result["message"])
        nano = self.provider(result, "nanogpt")
        self.assertEqual((nano["using"], nano["auto"]), ("paygo", False))
        result = self.api.use(self.api.UseBody(provider="opencode-zen", label="work"))
        self.assertEqual(self.provider(result, "opencode")["using"], "work")

    def test_auto_toggle_turns_on_only_when_asked(self):
        result = self.api.auto(self.api.AutoBody(provider="opencode", on=True))
        self.assertTrue(self.provider(result, "opencode")["auto"])
        self.assertFalse(self.provider(result, "nanogpt")["auto"])
        result = self.api.auto(self.api.AutoBody(provider="opencode", on=False))
        self.assertFalse(self.provider(result, "opencode")["auto"])

    def test_bad_requests_are_400s(self):
        with self.assertRaises(self.api.HTTPException) as caught:
            self.api.use(self.api.UseBody(provider="nanogpt", label="missing"))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("No NanoGPT account named", caught.exception.detail)


@unittest.skipIf(fastapi is None, "fastapi is not installed")
class SettingsPageCase(_ApiCase):
    """Settings → Plugins → Accounts: everything the terminal commands do, without them."""

    def test_settings_lists_every_provider_with_or_without_keys(self):
        page = self.api.settings()
        names = [p["name"] for p in page["providers"]]
        self.assertIn("groq", names)
        self.assertIn("cerebras", names)  # no key saved, still listed so one can be added
        cerebras = self.provider(page, "cerebras")
        self.assertEqual((cerebras["keys"], cerebras["label"]), ([], "Cerebras"))
        self.assertTrue(cerebras["signup"].startswith("https://"))
        self.assertTrue(cerebras["note"])
        self.assertIn("show_paid", page)
        self.assertNotIn("sk-sub", repr(page))
        self.assertNotIn("oc-work-key", repr(page))

    def test_add_saves_the_key_and_never_returns_it(self):
        result = self.api.add(self.api.AddBody(provider="cerebras", label="main", secret="  cb-key-main  "))
        self.assertIn("Saved cerebras key 'main'", result["message"])
        self.assertIn("starts with", result["message"])  # the first key becomes the starting one
        self.assertNotIn("cb-key-main", repr(result))
        self.assertEqual(keystore.get_key("cerebras", "main").secret, "cb-key-main")

    def test_add_rejects_what_is_not_a_key(self):
        for secret in ("", "two words", "x" * 1001):
            with self.assertRaises(self.api.HTTPException) as caught:
                self.api.add(self.api.AddBody(provider="groq", label="b", secret=secret))
            self.assertEqual(caught.exception.status_code, 400)
        with self.assertRaises(self.api.HTTPException):
            self.api.add(self.api.AddBody(provider="groq", label="again", secret="gq-key-a"))  # duplicate key
        with self.assertRaises(self.api.HTTPException):
            self.api.add(self.api.AddBody(provider="not-a-provider", label="x", secret="abc"))

    def test_nanogpt_kind_chosen_by_hand_skips_detection(self):
        asked = []
        self.patch(nanogpt, "detect_kind", lambda key: asked.append(key) or "paygo")
        self.api.add(self.api.AddBody(provider="nanogpt", label="extra", secret="sk-extra", kind="subscription"))
        self.assertEqual(asked, [])
        self.assertEqual(nanogpt.get_account("extra").kind, "subscription")
        self.api.add(self.api.AddBody(provider="nanogpt", label="found", secret="sk-found", kind="detect"))
        self.assertEqual(asked, ["sk-found"])

    def test_rename_remove_skip_and_model_lists(self):
        result = self.api.rename(self.api.RenameBody(provider="opencode", old="work", new="office"))
        self.assertEqual({k["label"] for k in self.provider(result, "opencode")["keys"]}, {"personal", "office"})
        result = self.api.skip(self.api.SkipBody(provider="groq", label="a", on=True))
        self.assertTrue(self.provider(result, "groq")["keys"][0]["skip"])
        result = self.api.remove(self.api.LabelBody(provider="opencode", label="office"))
        self.assertEqual([k["label"] for k in self.provider(result, "opencode")["keys"]], ["personal"])
        self.assertNotIn("OPENCODE_API_KEY_OFFICE", self.env)
        result = self.api.models(self.api.ModelsBody(mode="all"))
        self.assertTrue(result["show_paid"])
        with self.assertRaises(self.api.HTTPException):
            self.api.models(self.api.ModelsBody(mode="sometimes"))

    def test_removing_the_active_paid_key_says_none_is_chosen(self):
        keystore.add_key("opencode", "spare", "oc-spare-key")
        result = self.api.remove(self.api.LabelBody(provider="opencode", label="personal"))
        row = self.provider(result, "opencode")
        self.assertTrue(row["none_chosen"])
        self.assertEqual(row["using"], "")
        self.assertIn("No key is in use", result["message"])
        self.assertFalse(self.provider(result, "groq")["none_chosen"])

    def test_use_and_auto_from_the_page_return_the_page(self):
        result = self.api.settings_use(self.api.UseBody(provider="nanogpt", label="paygo"))
        self.assertEqual(self.provider(result, "nanogpt")["using"], "paygo")
        self.assertIn("cerebras", [p["name"] for p in result["providers"]])
        result = self.api.settings_auto(self.api.AutoBody(provider="groq", on=False))
        self.assertFalse(self.provider(result, "groq")["auto"])

    def test_nanogpt_check_runs_only_the_status_report(self):
        nano_commands = self.api._load_sibling("_accounts_plugin_nanogpt_commands", "nanogpt_commands.py")
        self.patch(nano_commands, "render_status", lambda label=None: f"status for {label}")
        self.assertEqual(self.api.nanogpt_check(self.api.LabelBody(provider="nanogpt", label="sub"))["message"],
                         "status for sub")



@unittest.skipIf(fastapi is None, "fastapi is not installed")
class ModelSettingsPageCase(_ApiCase):
    def setUp(self):
        super().setUp()
        import accounts_models as models

        self.models = models
        catalog = {"minimax/minimax-m4": {"id": "minimax/minimax-m4", "name": "MiniMax M4", "context": 1_000_000,
                                          "max_output": 524_288, "reasoning_efforts": [], "subscription": True, "pricing": {}}}
        self.patch(models, "catalog", lambda stale_ok=True: catalog)
        models._settings_cache.clear()
        self.patch(self.api, "_hermes_context", lambda provider, model: 777)
        self.patch(self.api, "_session_model", lambda sid: ("nanogpt", "minimax/minimax-m4") if sid else ("", ""))
        self.patch(self.api, "_default_model", lambda: ("nanogpt", "deepseek/x", ""))
        self.overrides = {}
        self.patch(models, "context_override", lambda p, m: self.overrides.get((p, m)))
        self.patch(models, "set_context_override", lambda p, m, v: self.overrides.__setitem__((p, m), v) if v else self.overrides.pop((p, m), None))

    def test_page_opens_on_the_chats_model_with_nanogpts_limits(self):
        page = self.api.model_settings(provider="", model="", session="s1")
        self.assertEqual((page["provider"], page["model"]), ("nanogpt", "minimax/minimax-m4"))
        self.assertEqual(page["detected"]["context"], 1_000_000)
        self.assertEqual(page["detected"]["context_source"], "NanoGPT")
        self.assertEqual(page["detected"]["auto_max_output"], 65_536)
        self.assertEqual(page["nanogpt"]["active_key_kind"], "subscription")  # the "sub" account is active
        self.assertEqual(self.api.model_settings(provider="", model="", session="")["model"], "deepseek/x")
        # Live composer model wins on an untitled chat (no stored session yet) or after a model switch.
        live = self.api.model_settings(provider="", model="", session="", live_model="minimax/minimax-m4")
        self.assertEqual((live["provider"], live["model"]), ("nanogpt", "minimax/minimax-m4"))
        self.assertEqual(live["current"]["model"], "minimax/minimax-m4")

    def test_save_keeps_values_and_the_context_override(self):
        body = self.api.ModelSettingsBody(provider="nanogpt", model="minimax/minimax-m4", scope="model",
                                          values={"max_output": 90000, "sampling": {"temperature": 0.4},
                                                  "nanogpt_provider": {"id": "novita"}},
                                          context_window=300000, set_context=True)
        page = self.api.save_model_settings(body)
        self.assertEqual(page["saved"]["max_output"], 90000)
        self.assertEqual(page["saved"]["nanogpt_provider"], {"id": "novita", "strict": False})
        self.assertEqual(self.overrides[("nanogpt", "minimax/minimax-m4")], 300000)
        page = self.api.save_model_settings(self.api.ModelSettingsBody(
            provider="nanogpt", model="minimax/minimax-m4", values={}, context_window=None, set_context=True))
        self.assertEqual(page["saved"], {})
        self.assertNotIn(("nanogpt", "minimax/minimax-m4"), self.overrides)

    def test_bad_values_are_400s(self):
        with self.assertRaises(self.api.HTTPException):
            self.api.save_model_settings(self.api.ModelSettingsBody(
                provider="nanogpt", model="m", values={"sampling": {"temperature": 9}}))
    def test_a_bad_context_number_saves_nothing(self):
        body = self.api.ModelSettingsBody(provider="nanogpt", model="minimax/minimax-m4", set_context=True,
                                          context_window=300, values={"max_output": 90000})
        with self.assertRaises(self.api.HTTPException):
            self.api.save_model_settings(body)
        self.assertEqual(self.models.saved("nanogpt", "minimax/minimax-m4")[0], {})

    def test_resetting_another_model_keeps_the_page_where_it_is(self):
        self.models.save_settings("groq", "x", "model", {"max_output": 4096})
        page = self.api.save_model_settings(self.api.ModelSettingsBody(
            provider="groq", model="x", set_context=True, session="s1",
            view_provider="nanogpt", view_model="minimax/minimax-m4"))
        self.assertEqual((page["provider"], page["model"]), ("nanogpt", "minimax/minimax-m4"))
        self.assertEqual(page["current"]["model"], "minimax/minimax-m4")
        self.assertNotIn("x", [row["model"] for row in page["customised"]])


@unittest.skipIf(fastapi is None, "fastapi is not installed")
class CurrentChatCase(unittest.TestCase):
    """The open chat's provider and model, read from a real Hermes session store (compressed chats too)."""

    def test_the_chats_provider_and_model_are_read_from_hermes(self):
        import tempfile

        try:
            from persistence.conversation.sessions import NewSession
            from persistence.conversation.usage import BillingRoute, TokenCounts, UsageDelta
            from persistence_assembly import close_all_stores, open_persistence, profile_scope
        except Exception:
            self.skipTest("Hermes is not importable")
        import persistence_assembly

        api = _load_api()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            scope = profile_scope(home=Path(home))
            store = open_persistence(scope, eager=True)
            store.sessions.create(NewSession(session_id="chat-1", source="desktop", model="minimax/minimax-m4"))
            store.usage.queue_usage("chat-1", UsageDelta(
                tokens=TokenCounts(input_tokens=5), api_call_count=1,
                route=BillingRoute(model="minimax/minimax-m4", billing_provider="nanogpt")))
            self.assertTrue(store.usage.flush_usage())
            original = persistence_assembly.profile_scope
            persistence_assembly.profile_scope = lambda *a, **k: scope
            try:
                self.assertEqual(api._session_model("chat-1"), ("nanogpt", "minimax/minimax-m4"))
                self.assertEqual(api._session_provider("chat-1"), "nanogpt")
                self.assertEqual(api._session_model("no-such-chat"), ("", ""))
                self.assertEqual(api._session_model(""), ("", ""))
            finally:
                persistence_assembly.profile_scope = original
                close_all_stores()

if __name__ == "__main__":
    unittest.main()
