"""Desktop Extras: the agent half is empty on purpose.

The work is in ``dashboard/plugin_api.py`` (read-only routes over the session
database, for Session Context) and ``desktop/plugin.js`` (both Desktop
features). This file exists so the package can be listed in
``plugins.enabled``: Hermes only imports a user plugin's backend routes once
the plugin is enabled, so without an agent half the Context tab has nothing to
call.
"""


def register(ctx) -> None:
    return None
