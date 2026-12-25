"""Desktop Extras: the agent half.

Prompt control (``prompt_control.py``) takes the prompt parts you unticked out of each request. The rest of the
plugin needs nothing here: Session Context is ``dashboard/plugin_api.py`` (routes over the session database) and
``desktop/plugin.js``, Word Suggest is ``desktop/plugin.js`` alone.
"""

import logging

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    try:
        from . import prompt_control

        ctx.register_middleware("llm_request", prompt_control.request_middleware)
        ctx.register_hook("pre_llm_call", prompt_control.remember_message)
    except Exception as exc:  # noqa: BLE001 - the Desktop features work without it
        logger.warning("desktop-extras: prompt control is not available on this Hermes (%s)", exc)
