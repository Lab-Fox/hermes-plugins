"""Accounts: ``hermes keys`` / ``/keys``, ``hermes nanogpt`` / ``/nanogpt``,
``hermes opencode`` / ``/opencode``, the Desktop key menu and the NanoGPT
image backend.

The key store and the provider profiles live in the model-provider half
(``plugins/model-providers/accounts/``) because Hermes loads model-provider
plugins on their own path, before general plugins. This half adds the
commands, the Desktop menu backend (``dashboard/plugin_api.py``) and the image
generation backend that used to be the ``nanogpt-image`` plugin.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    from . import keys_commands, nanogpt_commands, opencode_commands

    ctx.register_command(
        "keys", keys_commands.slash,
        description="Show or switch the active API key of a model provider",
        args_hint="[use <provider> <label> | models all|free | auto <provider|all> on|off | providers]")
    ctx.register_cli_command(
        name="keys", help="Manage and switch API keys for free-tier, built-in and paid providers",
        setup_fn=keys_commands.setup_parser, handler_fn=keys_commands.handle,
        description="Save several API keys per provider under labels and choose which one Hermes uses.")

    ctx.register_command(
        "nanogpt", nanogpt_commands.slash,
        description="Show or switch the active NanoGPT key",
        args_hint="[use <label> | status]")
    ctx.register_cli_command(
        name="nanogpt", help="Manage and switch NanoGPT API keys",
        setup_fn=nanogpt_commands.setup_parser, handler_fn=nanogpt_commands.handle,
        description="Save several NanoGPT keys under labels and choose which one Hermes uses.")

    ctx.register_command(
        "opencode", opencode_commands.slash,
        description="Show or switch the active OpenCode account, or list the free models",
        args_hint="[use <label> | free]")
    ctx.register_cli_command(
        name="opencode", help="Manage and switch OpenCode accounts (API keys)",
        setup_fn=opencode_commands.setup_parser, handler_fn=opencode_commands.handle,
        description="Save several OpenCode Console API keys under labels and choose which one "
                    "Hermes uses. `hermes opencode free` lists Zen's free models, which need no account.")

    try:
        # Model settings (max output, temperature, top_p, ...) on every main-chat request, any
        # provider. NanoGPT's output budget and provider choice are set by its profile instead.
        register_middleware = getattr(ctx, "register_middleware", None)
        if register_middleware is not None:
            register_middleware("llm_request", keys_commands._module("accounts_models").request_middleware)
    except Exception as exc:  # noqa: BLE001 -- the key commands must still load
        logger.warning("accounts: model settings are not applied to requests (%s)", exc)

    try:
        # Imported here, not at the top: it needs Hermes's image_gen modules,
        # and a Hermes without them must still get the key commands.
        from . import nanogpt_image

        ctx.register_image_gen_provider(nanogpt_image.NanoGPTImageGenProvider())
    except Exception as exc:  # noqa: BLE001 -- the image backend is optional; the commands are not
        logger.warning("accounts: the NanoGPT image backend is unavailable (%s)", exc)
