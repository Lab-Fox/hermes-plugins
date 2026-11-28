"""``register(ctx)``: every old command keeps its name, and the NanoGPT image backend moves in."""

from __future__ import annotations

import unittest
from importlib import import_module

import _support  # noqa: F401 -- puts the plugin halves on the path


class FakeContext:
    def __init__(self):
        self.commands, self.cli_commands, self.image_providers = {}, {}, []

    def register_command(self, name, handler, **_kwargs):
        self.commands[name] = handler

    def register_cli_command(self, *, name, setup_fn, handler_fn, **_kwargs):
        self.cli_commands[name] = (setup_fn, handler_fn)

    def register_image_gen_provider(self, provider):
        self.image_providers.append(provider)


class RegisterCase(unittest.TestCase):
    def test_commands_and_image_backend_are_registered(self):
        ctx = FakeContext()
        import_module("accounts").register(ctx)
        self.assertEqual(set(ctx.commands), {"keys", "nanogpt", "opencode"})
        self.assertEqual(set(ctx.cli_commands), {"keys", "nanogpt", "opencode"})
        try:
            import_module("accounts.nanogpt_image")
        except Exception as exc:  # pragma: no cover - only without Hermes's image_gen modules
            self.skipTest(f"Hermes image_gen modules unavailable: {exc}")
        self.assertEqual([p.provider_id for p in ctx.image_providers], ["nanogpt"])

    def test_image_key_order_is_unchanged(self):
        try:
            image = import_module("accounts.nanogpt_image")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"Hermes image_gen modules unavailable: {exc}")
        env = {"NANOGPT_IMAGE_API_KEY": "img-key", "NANOGPT_API_KEY": "chat-key",
               "HERMES_CUSTOM_NANOGPT_API_KEY": "custom-key"}
        original = image.get_secret
        self.addCleanup(setattr, image, "get_secret", original)
        image.get_secret = lambda name: env.get(name, "")
        for expected in ("img-key", "chat-key", "custom-key", None):
            self.assertEqual(image._resolve_api_key(), expected)
            if env:
                env.pop(next(iter(env)))


if __name__ == "__main__":
    unittest.main()
