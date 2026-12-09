"""Per-provider automatic switching: on for free providers, off for the paid ones.

NanoGPT and OpenCode were manual-only plugins by design. In the shared store
they must stay manual unless the user names them, and even then NanoGPT may
only switch to subscription-only keys, so a subscription key running out never
silently spends a Pay As You Go balance.
"""

from __future__ import annotations

import unittest

from _support import StoreCase, keystore

import accounts_nanogpt as nanogpt  # noqa: E402
import accounts_opencode as opencode  # noqa: E402

KINDS = {"sk-sub": "subscription", "sk-sub2": "subscription", "sk-pay": "paygo", "sk-mixed": "mixed"}


class SwitchingCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.patch(nanogpt, "subscription_usage", lambda key, timeout=4.0: None)
        self.patch(nanogpt, "detect_kind", lambda key: KINDS.get(key, "unknown"))
        self.slash = self.keys_commands.slash

    def save_everything(self):
        keystore.add_key("groq", "a", "gq-key-a")
        keystore.add_key("groq", "b", "gq-key-b")
        for label, key in (("sub", "sk-sub"), ("sub2", "sk-sub2"), ("paygo", "sk-pay"),
                           ("mixed", "sk-mixed"), ("odd", "sk-odd")):
            nanogpt.add_account(label, key)
        opencode.add_account("personal", "oc-personal-key")
        opencode.add_account("work", "oc-work-key")

    def labels(self, provider):
        return [k.label for k in keystore.cycle_order(provider)]

    def test_defaults_free_on_paid_off(self):
        self.save_everything()
        self.assertTrue(keystore.auto_cycle("groq"))
        self.assertEqual(self.labels("groq"), ["a", "b"])
        for provider in ("nanogpt", "opencode", "opencode-zen", "opencode-go"):
            self.assertFalse(keystore.auto_cycle(provider), provider)
        self.assertEqual(self.labels("nanogpt"), ["sub"])
        self.assertEqual(self.labels("opencode-zen"), ["personal"])
        self.assertEqual(self.labels("opencode-go"), ["personal"])
        self.assertTrue(keystore.auto_cycle("never-seen-free-provider"))  # unknown sections: free default
        self.assertFalse(nanogpt.auto_cycle() or opencode.auto_cycle())

    def test_switching_and_adding_never_turn_auto_on(self):
        self.save_everything()
        nanogpt.use_account("paygo")
        opencode.use_account("work")
        self.slash("use opencode-go personal")
        nanogpt.adopt_existing_keys()
        self.assertFalse(nanogpt.auto_cycle())
        self.assertFalse(opencode.auto_cycle())
        self.assertEqual(self.labels("nanogpt"), ["paygo"])
        self.assertEqual(self.labels("opencode"), ["personal"])

    def test_auto_all_on_leaves_the_paid_providers_manual(self):
        self.save_everything()
        self.slash("auto groq off")
        message = self.slash("auto all on")
        self.assertIn("groq: Hermes moves to the next saved key", message)
        self.assertIn("nanogpt, opencode stay manual", message)
        self.assertTrue(keystore.auto_cycle("groq"))
        self.assertFalse(keystore.auto_cycle("nanogpt"))
        self.assertFalse(keystore.auto_cycle("opencode"))

    def test_nanogpt_auto_only_ever_switches_to_subscription_keys(self):
        self.save_everything()
        message = self.slash("auto nanogpt on")
        self.assertIn("never spent by itself", message)
        self.assertTrue(nanogpt.auto_cycle())
        self.assertEqual(self.labels("nanogpt"), ["sub", "sub2"])  # no paygo, mixed or unknown key
        nanogpt.use_account("mixed")  # picked by hand: used, but never switched to
        self.assertEqual(self.labels("nanogpt"), ["mixed", "sub", "sub2"])
        self.slash("auto all off")
        self.assertEqual(self.labels("nanogpt"), ["mixed"])

    def test_opencode_auto_on_by_name_feeds_both_providers(self):
        self.save_everything()
        self.assertIn("both opencode-zen and opencode-go", self.slash("auto opencode-zen on"))
        self.assertEqual(self.labels("opencode-go"), ["personal", "work"])
        self.assertEqual(self.dropped[-1], "opencode")  # one section, its pools rebuilt
        self.slash("auto opencode off")
        self.assertEqual(self.labels("opencode-zen"), ["personal"])

    def test_paid_providers_are_listed_switched_and_never_take_keys_in_chat(self):
        self.save_everything()
        providers = self.slash("providers")
        self.assertIn("nanogpt", providers)
        self.assertIn("opencode", providers)
        self.assertIn("nanogpt now starts with key 'paygo'", self.slash("use nano-gpt paygo"))
        self.assertEqual(nanogpt.active_account().label, "paygo")
        self.assertIn("terminal", self.slash("add nanogpt extra sk-in-chat"))
        self.assertNotIn("sk-in-chat", self.env.values())
        listing = self.slash("")
        self.assertIn("nanogpt   [auto-cycle off]", listing)
        self.assertNotIn("sk-pay", listing)

    def test_keys_use_adopts_builtin_env_keys_for_paid_providers(self):
        self.env["OPENCODE_GO_API_KEY"] = "oc-go-builtin"
        self.assertIn("opencode now starts with key 'main'", self.slash("use opencode main"))
        self.assertEqual(opencode.active_account().env_var, "OPENCODE_API_KEY_MAIN")
        self.assertEqual(self.env["OPENCODE_API_KEY_MAIN"], "oc-go-builtin")


if __name__ == "__main__":
    unittest.main()
