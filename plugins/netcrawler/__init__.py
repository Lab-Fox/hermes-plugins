"""NetCrawler v2.0.0 — Hermes v1.1.1 Python SDK plugin.

Exports ``plugin`` declaring:
  * 11 tools in the ``netcrawler`` toolset (search, fetch, crawl, status,
    extract, corpus, api, browse, session, replay, probe)
  * A keyless ``WebSearchProvider`` (``name="netcrawler"``)
  * ``/netcrawler`` slash command and ``hermes netcrawler`` CLI subcommands
  * ``corpus-maintenance`` idle task
  * Bundled ``netcrawler`` skill

All engine code lives under ``core/`` and stays Hermes-free.
"""

from __future__ import annotations

import logging
from typing import Callable

from hermes_sdk import Plugin, SetupContext

from .commands import commands_plugin
from .provider import make_web_provider
from .runtime import bind_runtime, release_runtime
from .tools import tools_plugin

logger = logging.getLogger("netcrawler")

plugin = Plugin()
plugin.include(tools_plugin)
plugin.include(commands_plugin)
plugin.provider(make_web_provider, optional=True)
plugin.skill("netcrawler", "skills/netcrawler/SKILL.md")


@plugin.setup
def setup(ctx: SetupContext) -> None:
    rt = bind_runtime(ctx.services)
    ctx.on_cleanup(lambda: release_runtime(rt))
    logger.info("NetCrawler v2.0.0 activated (profile=%s)", ctx.services.profile)
