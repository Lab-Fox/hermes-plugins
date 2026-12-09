"""Keys saved only through Accounts must keep their provider in the model pickers.

Hermes lists a provider in the pickers when its env var is set or its credential
pool has a usable row. Its provider settings delete their own var (and the pool
rows sourced from it) when a key is removed there. So every saved key lives in a
var of its own, and every provider's pool holds at least the active key.
"""

from __future__ import annotations

import unittest

from _support import StoreCase, keystore as store

import accounts_nanogpt as nanogpt  # noqa: E402


class _Base(StoreCase):
    def setUp(self):
        super().setUp()
        self.patch(store, "LEGACY_ENV_VARS", {"groq": ("GROQ_API_KEY",), "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY")})
        self.patch(store, "ENV_MIRROR", {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY"})
        self.unsuppressed: list[tuple[str, str]] = []
        self.patch(store, "_unsuppress", lambda name, env: self.unsuppressed.append((name, env)))


class OwnVarsCase(_Base):
    def test_deleting_the_key_in_hermes_settings_leaves_the_saved_key_working(self):
        self.env["GROQ_API_KEY"] = "gq-typed-in-hermes"
        store.add_key("groq", "second", "gq-second")
        main = store.get_key("groq", "main")
        self.assertEqual(main.env_var, "GROQ_API_KEY_MAIN")
        self.env.pop("GROQ_API_KEY")  # what a delete in Hermes's provider settings does
        self.assertEqual(store.get_key("groq", "main").secret, "gq-typed-in-hermes")
        store.sync_all()  # next start: the mirror is written again from the active key
        self.assertEqual(self.env["GROQ_API_KEY"], "gq-typed-in-hermes")

    def test_a_key_typed_into_hermes_settings_later_becomes_the_free_tier_choice(self):
        store.add_key("groq", "mine", "gq-mine")
        self.env["GROQ_API_KEY"] = "gq-new-in-hermes"  # replaced in Hermes's settings
        store.sync_all()
        active = store.active_key("groq")
        self.assertEqual(active.secret, "gq-new-in-hermes")
        self.assertEqual(active.env_var, "GROQ_API_KEY_MAIN")
        self.assertEqual(store.get_key("groq", "mine").secret, "gq-mine")  # nothing lost

    def test_a_new_hermes_key_never_becomes_active_for_paid_providers(self):
        self.patch(nanogpt, "detect_kind", lambda key: self.fail("adoption must not contact NanoGPT"))
        store.add_key("nanogpt", "sub", "sk-sub", {"kind": "subscription"})
        self.env["NANOGPT_API_KEY"] = "typed-in-hermes"
        store.sync_all()
        self.assertEqual(store.active_key("nanogpt").label, "sub")
        self.assertEqual(store.key_for_secret("nanogpt", "typed-in-hermes").kind, "unknown")

    def test_rows_adopted_before_2_0_1_get_their_own_var_on_start(self):
        self.env["GEMINI_API_KEY"] = "g-old"
        store.add_key("gemini", "b", "g-b")
        data = store._mutable()
        store._section(data, "gemini")["keys"]["main"] = {"env": "GEMINI_API_KEY"}  # the old layout
        store._save(data)
        self.dropped.clear()
        self.assertEqual(store._repoint_hermes_vars("gemini"), 1)
        main = store.get_key("gemini", "main")
        self.assertEqual((main.env_var, main.secret), ("GEMINI_API_KEY_MAIN", "g-old"))
        self.assertEqual(self.env["GEMINI_API_KEY"], "g-old")  # Hermes's var keeps its value
        self.assertEqual(self.dropped, ["gemini"])
        self.assertEqual(store._repoint_hermes_vars("gemini"), 0)  # once only

    def test_own_var_skips_a_name_another_row_already_uses(self):
        store.add_key("groq", "main", "gq-1")
        store.rename_key("groq", "main", "work")  # still GROQ_API_KEY_MAIN
        self.env["GROQ_API_KEY"] = "gq-2"
        adopted = store.adopt_existing_keys("groq")
        self.assertEqual([(k.label, k.env_var) for k in adopted], [("main", "GROQ_API_KEY_MAIN_2")])
        self.assertEqual(store.get_key("groq", "work").secret, "gq-1")


class RepairActiveCase(_Base):
    def test_free_tier_falls_back_to_the_next_key_with_a_secret(self):
        store.add_key("groq", "a", "gq-a")
        store.add_key("groq", "b", "gq-b")
        self.env.pop("GROQ_API_KEY_A")
        self.assertEqual(store._repair_active("groq").label, "b")
        self.assertIsNone(store._repair_active("groq"))  # nothing to repair now

    def test_nanogpt_falls_back_only_to_a_subscription_key(self):
        store.add_key("nanogpt", "a", "sk-a", {"kind": "subscription"})
        store.add_key("nanogpt", "pay", "sk-pay", {"kind": "paygo"})
        self.env.pop("NANOGPT_API_KEY_A")
        self.assertIsNone(store._repair_active("nanogpt"))  # never moves onto the balance
        self.assertEqual(store.active_key("nanogpt").label, "a")
        store.add_key("nanogpt", "sub2", "sk-sub2", {"kind": "subscription"})
        self.assertEqual(store._repair_active("nanogpt").label, "sub2")

    def test_opencode_waits_for_a_pick_unless_one_account_is_left(self):
        store.add_key("opencode", "a", "oc-a")
        store.add_key("opencode", "b", "oc-b")
        store.add_key("opencode", "c", "oc-c")
        self.env.pop("OPENCODE_API_KEY_A")
        self.assertIsNone(store._repair_active("opencode"))  # two left: the user chooses
        self.assertEqual(store.active_key("opencode").label, "a")
        self.env.pop("OPENCODE_API_KEY_C")
        self.assertEqual(store._repair_active("opencode").label, "b")  # the only one left, as a first key is


class RemoveCase(_Base):
    def test_a_var_made_by_hand_for_the_old_store_is_kept(self):
        self.env["GROQ_API_KEY_2"] = "gq-hand"
        data = store._mutable()
        store._section(data, "groq").update(active="hand", keys={"hand": {"env": "GROQ_API_KEY_2"}})
        store._save(data)
        store.remove_key("groq", "hand")
        self.assertEqual(self.env["GROQ_API_KEY_2"], "gq-hand")

    def test_own_vars_go_with_their_key_even_after_a_rename(self):
        store.add_key("groq", "a", "gq-a")
        store.rename_key("groq", "a", "work")
        store.remove_key("groq", "work")
        self.assertNotIn("GROQ_API_KEY_A", self.env)

    def test_hermes_vars_are_never_deleted(self):
        store.add_key("gemini", "keep", "g-keep")
        data = store._mutable()
        store._section(data, "gemini")["keys"]["x"] = {"env": "GOOGLE_API_KEY", "own": True}
        store._save(data)
        self.env["GOOGLE_API_KEY"] = "g-x"
        store.remove_key("gemini", "x")
        self.assertEqual(self.env["GOOGLE_API_KEY"], "g-x")


    def test_removing_the_active_nanogpt_key_never_moves_onto_the_balance(self):
        store.add_key("nanogpt", "a-sub", "sk-a", {"kind": "subscription"})
        store.add_key("nanogpt", "pay", "sk-pay", {"kind": "paygo"})
        store.add_key("nanogpt", "mix", "sk-mix", {"kind": "mixed"})
        store.remove_key("nanogpt", "a-sub")
        self.assertIsNone(store.active_key("nanogpt"))  # alphabetical order would have picked "mix"
        self.assertEqual(store.cycle_order("nanogpt"), [])
        store.add_key("nanogpt", "sub2", "sk-sub2", {"kind": "subscription"})
        store.add_key("nanogpt", "sub3", "sk-sub3", {"kind": "subscription"})
        store.use_key("nanogpt", "sub3")
        store.set_skip("nanogpt", "sub2", True)
        store.add_key("nanogpt", "sub4", "sk-sub4", {"kind": "subscription"})
        store.remove_key("nanogpt", "sub3")
        self.assertEqual(store.active_key("nanogpt").label, "sub4")  # a key left out of switching is passed over

    def test_removing_the_active_opencode_account_waits_for_a_pick(self):
        for label in ("a", "b", "c"):
            store.add_key("opencode", label, f"oc-{label}")
        store.remove_key("opencode", "a")
        self.assertIsNone(store.active_key("opencode"))
        store.use_key("opencode", "b")
        store.remove_key("opencode", "b")
        self.assertEqual(store.active_key("opencode").label, "c")  # the only one left

    def test_removing_the_active_free_key_moves_to_a_key_that_has_a_secret(self):
        store.add_key("groq", "a", "gq-a")
        store.add_key("groq", "b", "gq-b")
        store.add_key("groq", "c", "gq-c")
        self.env.pop("GROQ_API_KEY_B")
        store.remove_key("groq", "a")
        self.assertEqual(store.active_key("groq").label, "c")
        self.assertEqual(self.env["GROQ_API_KEY"], "gq-c")

    def test_a_removed_key_still_in_a_hermes_var_is_not_taken_in_again(self):
        self.patch(nanogpt, "detect_kind", lambda key: "paygo")
        self.env["NANOGPT_API_KEY"] = "sk-hermes"
        store.add_key("nanogpt", "sub", "sk-sub", {"kind": "subscription"})  # takes in sk-hermes as "key"
        self.assertIsNotNone(store.key_for_secret("nanogpt", "sk-hermes"))
        store.remove_key("nanogpt", "key")
        store.sync_all()  # next start
        store.adopt_existing_keys("nanogpt")
        self.assertEqual([k.label for k in store.list_keys("nanogpt")], ["sub"])
        self.assertNotIn("sk-hermes", store.store_path().read_text(encoding="utf-8"))
        store.add_key("nanogpt", "back", "sk-hermes", {"kind": "paygo"})  # added again on purpose: it counts
        self.assertEqual(store.get_key("nanogpt", "back").secret, "sk-hermes")
        self.assertEqual(store._load()["providers"]["nanogpt"]["dismissed"], [])

    def test_a_new_key_typed_into_hermes_is_still_taken_in_after_a_removal(self):
        store.add_key("groq", "a", "gq-a")
        store.add_key("groq", "b", "gq-b")
        store.remove_key("groq", "a")
        self.env["GROQ_API_KEY"] = "gq-new"
        store.sync_all()
        self.assertEqual(store.active_key("groq").secret, "gq-new")


class HermesTypedKeysCase(_Base):
    def test_switching_saves_a_key_typed_into_hermes_before_rewriting_the_mirror(self):
        store.add_key("groq", "a", "gq-a")
        store.add_key("groq", "b", "gq-b")
        self.env["GROQ_API_KEY"] = "gq-typed"  # typed into Hermes's settings, same process
        store.use_key("groq", "b")
        self.assertEqual(self.env["GROQ_API_KEY"], "gq-b")
        self.assertIsNotNone(store.key_for_secret("groq", "gq-typed"))  # saved, not lost

    def test_removing_the_last_key_saves_a_key_typed_into_hermes_first(self):
        store.add_key("groq", "a", "gq-a")
        self.env["GROQ_API_KEY"] = "gq-typed"
        store.remove_key("groq", "a")
        self.assertEqual(store.active_key("groq").secret, "gq-typed")
        self.assertEqual(self.env["GROQ_API_KEY"], "gq-typed")

    def test_start_up_removes_only_pool_rows_accounts_did_not_put_there(self):
        # A row put in a paid pool outside Accounts (Hermes's credentials page) must not rotate,
        # and the rows Accounts seeds keep Hermes's rate-limit state across process starts.
        store.add_key("nanogpt", "sub", "sk-sub", {"kind": "subscription"})
        store.add_key("opencode", "work", "oc-work")
        store.add_key("groq", "a", "gq-a")
        self.dropped.clear()
        store.sync_all()
        self.assertEqual(self.dropped, [])
        self.assertEqual(sorted(self.foreign_dropped), ["nanogpt", "opencode"])

    def test_a_removed_key_only_in_the_process_environment_is_not_taken_in(self):
        self.patch(store, "_in_dotenv", lambda name: "")  # e.g. a Windows user variable
        store.add_key("groq", "a", "gq-a")
        store.add_key("groq", "b", "gq-b")
        store.remove_key("groq", "a")
        self.env["GROQ_API_KEY"] = "gq-a"
        store.sync_all()
        self.assertEqual([k.label for k in store.list_keys("groq")], ["b"])

    def test_a_removed_key_typed_into_the_mirror_again_is_taken_in(self):
        store.add_key("groq", "a", "gq-a")
        store.add_key("groq", "b", "gq-b")
        store.remove_key("groq", "a")
        self.assertEqual(self.env["GROQ_API_KEY"], "gq-b")
        self.env["GROQ_API_KEY"] = "gq-a"  # typed into Hermes's settings again, on purpose
        store.sync_all()
        self.assertEqual(store.active_key("groq").secret, "gq-a")
        self.assertEqual(self.env["GROQ_API_KEY"], "gq-a")  # not overwritten
        self.assertEqual(store._load()["providers"]["groq"]["dismissed"], [])


    def test_paid_auto_switching_with_no_key_chosen_sends_nothing(self):
        for label in ("a", "b", "c"):
            store.add_key("opencode", label, f"oc-{label}")
        store.set_auto_cycle("opencode", True)
        self.assertEqual([k.label for k in store.cycle_order("opencode")], ["a", "b", "c"])
        store.remove_key("opencode", "a")
        self.assertIsNone(store.active_key("opencode"))
        self.assertEqual(store.cycle_order("opencode"), [])  # the pool agrees with "no key chosen"
        store.add_key("groq", "x", "gq-x")
        store.add_key("groq", "y", "gq-y")
        data = store._mutable()
        store._section(data, "groq")["active"] = ""
        store._save(data)
        self.assertEqual([k.label for k in store.cycle_order("groq")], ["x", "y"])  # free tiers carry on


class WithdrawCase(_Base):
    def setUp(self):
        super().setUp()
        self.patch(nanogpt, "detect_kind", lambda key: self.fail("must not contact NanoGPT"))
        self.env["NANOGPT_API_KEY"] = "sk-hermes"
        store.add_key("nanogpt", "sub", "sk-sub", {"kind": "subscription"})
        store.use_key("nanogpt", "key")  # the key taken in from Hermes's settings is the one in use

    def hermes_delete(self, env_var, pool="nanogpt"):
        """What a delete in Hermes's provider settings does: the var goes and its source is suppressed."""
        self.env.pop(env_var, None)
        self.suppressed.add((pool, env_var))

    def test_a_paid_key_deleted_in_hermes_settings_stops_at_once(self):
        self.hermes_delete("NANOGPT_API_KEY")
        self.assertIsNone(store.usable_active("nanogpt"))
        self.assertEqual(store.cycle_order("nanogpt"), [])
        store.sync_all()  # next start: let go, and a subscription key takes over
        self.assertEqual([k.label for k in store.list_keys("nanogpt")], ["sub"])
        self.assertNotIn("NANOGPT_API_KEY_KEY", self.env)
        self.assertEqual(store.usable_active("nanogpt").label, "sub")

    def test_a_var_emptied_without_a_hermes_delete_is_not_withdrawn(self):
        self.env.pop("NANOGPT_API_KEY")
        self.assertEqual(store.usable_active("nanogpt").label, "key")
        store.sync_all()
        self.assertEqual(sorted(k.label for k in store.list_keys("nanogpt")), ["key", "sub"])

    def test_keys_added_in_accounts_survive_a_hermes_delete(self):
        store.use_key("nanogpt", "sub")
        self.hermes_delete("NANOGPT_API_KEY")
        self.hermes_delete("NANOGPT_API_KEY_SUB")  # even a suppression of its own var is lifted on use
        self.suppressed.discard(("nanogpt", "NANOGPT_API_KEY_SUB"))
        self.env["NANOGPT_API_KEY_SUB"] = "sk-sub"
        store.sync_all()
        self.assertEqual(store.usable_active("nanogpt").label, "sub")

    def test_a_key_another_hermes_var_still_holds_is_kept_in_place(self):
        self.patch(store, "LEGACY_ENV_VARS", {})
        self.env.update({"OPENCODE_ZEN_API_KEY": "oc-same", "OPENCODE_GO_API_KEY": "oc-same"})
        store.add_key("opencode", "personal", "oc-personal")  # takes in oc-same as "main", from Zen
        store.rename_key("opencode", "main", "work")
        store.use_key("opencode", "work")
        self.hermes_delete("OPENCODE_ZEN_API_KEY", pool="opencode-zen")  # Go keeps the same key
        self.assertEqual(store.usable_active("opencode").label, "work")
        store.sync_all()
        work = store.get_key("opencode", "work")
        self.assertTrue(work.active)
        self.assertEqual(work.meta["from"], "OPENCODE_GO_API_KEY")
        self.assertEqual(sorted(k.label for k in store.list_keys("opencode")), ["personal", "work"])

    def test_free_tier_keys_are_never_withdrawn(self):
        self.env["GROQ_API_KEY"] = "gq-hermes"
        store.add_key("groq", "b", "gq-b")  # takes in gq-hermes as "main", from GROQ_API_KEY
        self.hermes_delete("GROQ_API_KEY", pool="groq")
        store.sync_all()
        self.assertEqual(sorted(k.label for k in store.list_keys("groq")), ["b", "main"])


class UnsuppressCase(_Base):
    def test_adding_or_picking_a_key_lifts_a_hermes_suppression(self):
        store.add_key("nanogpt", "a", "sk-a", {"kind": "subscription"})
        store.add_key("nanogpt", "b", "sk-b", {"kind": "paygo"})
        store.use_key("nanogpt", "b")
        self.assertEqual(self.unsuppressed, [("nanogpt", "NANOGPT_API_KEY_A"), ("nanogpt", "NANOGPT_API_KEY_B"),
                                             ("nanogpt", "NANOGPT_API_KEY_B")])

    def test_unsuppress_reaches_every_pool_of_the_section(self):
        calls = []
        self.patch(store, "_unsuppress", type(self).real_unsuppress)
        try:
            import hermes_cli.auth as auth  # noqa: PLC0415
        except Exception:
            self.skipTest("Hermes is not importable")
        self.patch(auth, "unsuppress_credential_source", lambda pool, source: calls.append((pool, source)))
        store._unsuppress("opencode", "OPENCODE_API_KEY_A")
        self.assertEqual(calls, [("opencode-zen", "env:OPENCODE_API_KEY_A"), ("opencode-go", "env:OPENCODE_API_KEY_A")])

    real_unsuppress = staticmethod(store._unsuppress)


if __name__ == "__main__":
    unittest.main()
