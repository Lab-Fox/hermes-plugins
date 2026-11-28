# Archive: v1 plugins (not maintained)

These are the plugins as released in v1.0.0 to v1.2.0. Version 2.0.0 merged them:

| Old (here) | Replaced by |
|---|---|
| `plugins/provider-keys`, `plugins/model-providers/free-providers` | `plugins/accounts` + `plugins/model-providers/accounts` |
| `plugins/nanogpt-accounts`, `plugins/model-providers/nanogpt` | Accounts |
| `plugins/opencode-accounts`, `plugins/model-providers/opencode-accounts` | Accounts |
| `plugins/nanogpt-image` | Accounts |
| `plugins/session-context` | `plugins/desktop-extras` |
| `desktop-plugins/word-suggest` | Desktop Extras |

**Do not install these**, and never next to the new ones: the old model-provider folders register the
same providers as Accounts. The installers in the repository root move old copies out of a Hermes home
automatically, and Accounts takes over their saved keys on its first start.

The exact v1 releases are also available as the `v1.0.0`, `v1.1.0` and `v1.2.0` tags.
