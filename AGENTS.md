# For AI agents

To install these plugins into Hermes, follow **"Instructions for AI agents"** in [README.md](README.md).

In short: clone the repository, run `install.ps1` (Windows) or `install.sh` (macOS/Linux), run
`hermes plugins enable <id>` for each plugin, `hermes pm repair` if NetCrawler is installed, restart
Hermes, then tell the user to switch on the Desktop parts under Capabilities → Plugins.

Never ask the user to paste an API key into a chat; they add keys in Settings → Plugins → Accounts.
Never install anything from `archive/`.
