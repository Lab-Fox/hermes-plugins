# Hermes plugins

Plugins for [Hermes Agent](https://github.com/NousResearch/hermes-agent) and Hermes Desktop.
Built and used on Windows 11 with Hermes Desktop.

| Plugin | What it does | How you use it |
|---|---|---|
| **Accounts** | Several API keys per model provider, switched by hand or automatically when one hits its limit. Adds free-tier providers to the model picker, NanoGPT (subscription / Pay As You Go keys), OpenCode accounts, and NanoGPT image generation. **Model settings**: context window and max output (Auto or your own number), the NanoGPT provider for a model, and temperature / top P / top K... (Default until set) | Gear icon on the plugin's card (**Settings → Plugins → Accounts**): add keys, pick the one in use, auto-switch on/off; **Model settings** underneath it. During a chat: the key menu at the bottom right of the status bar |
| **Desktop Extras** | **Session Context**: a context meter like Hermes's own whose popover also shows the whole chat's tokens, cache, cost, speed and models, plus a tab with every message, where you also choose **what is sent to the AI**: the whole prompt, single parts of it, or nothing (a plain chatbot). **Word Suggest**: word completion and spelling fixes in the message box | Click the meter at the bottom right. Type in the message box: Tab takes a word; Up, Left/Right and Enter pick another. Gear icon for the switches |
| **NetCrawler** | Keyless web search, page reading that steps up to a real browser when needed, site crawling, structured extraction and a local searchable corpus | Nothing to do: the agent uses its `net_*` tools when it needs the web. Gear icon for crawl limits, robots.txt and a proxy |
| **Resourceful** | Gets the agent to use what it already has: names the installed skills and tools that fit each message, and suggests a web search when it keeps failing the same way | Nothing to do. Gear icon to turn each kind of hint on or off |
| **Publish Guard** | Checks what is about to leave your PC before the agent pushes, publishes, uploads or deploys it: your real keys, credentials and personal details block it; making something public asks you first | Nothing to do. Gear icon to add emails or words to watch for |

Version 2.0.0 merged the earlier plugins: **Accounts** replaces Provider Keys, Free Providers, NanoGPT
Accounts, OpenCode Accounts and NanoGPT Image; **Desktop Extras** replaces Session Context and Word
Suggest. The old ones are kept, unmaintained, in [`archive/v1`](archive/v1); do not install them next
to the new ones. Accounts takes over their saved keys automatically.

Version 2.4.0: **NetCrawler** (`2.2.0`) adds `/llms.txt` crawl seeding, RSS/Atom feed harvesting (`net_api(kind="feed")`),
unified `diff_summary` on changed `net_fetch` pages, and `/netcrawler search <query>`. **Publish Guard** (`1.4.0`) adds
built-in cloud/AI vendor token detection, `docker push` / `rsync` / `scp` upload checks, `ignore_paths` globs (real `.env`
keys stay blocked everywhere), and `/publish-guard status|list`. **Resourceful** (`1.3.0`) adds targeted local recovery tips
for repeated failure classes and `/resourceful status`. **Accounts** (`2.3.0`) follows Desktop's live composer model on
untitled/switched chats, scopes all queries by profile, adds sampling presets (`Balanced`/`Creative`/`Deterministic`) and
status-bar quick shortcuts (`Check NanoGPT quota`, `Model settings…`, `Manage API keys…`). **Desktop Extras** (`2.3.0`)
adds one-click Prompt Control presets (`Full Agent`, `Lean Coding`, `Chat + Memory`, `Plain Chatbot`), message role/search
filtering, Markdown summary copy, and profile-scoped queries. `install.ps1` / `install.sh` now keep extra Hermes profiles
(`profiles/*/plugins/`) in sync automatically.

Version 2.3.0: **Desktop Extras** (`2.2.0`) can leave out the system prompt, tools and added notes, all or part by part, for
all chats or one. **NetCrawler** (`2.1.0`), **Publish Guard** (`1.3.0`) and **Resourceful** (`1.2.0`) are
migrated to the Hermes v1.1+ Python SDK (`hermes_sdk`), running in `plugins.isolation: host`. NetCrawler adds
resumable SQLite-frontier crawls (`resume_job_id`), batch `net_fetch(urls=...)`, page change detection
(`changed` / `prev_content_hash`) and link-graph queries (`net_corpus(action="links")`); Publish Guard adds
`--staged` scans and outbound `net_replay`/`net_probe` secret guards; **Accounts** and **Desktop Extras**
declare `provides_middleware: [llm_request]` in `plugin.yaml`.

Version 2.2.0 is tested on Hermes 1.1.1. **Publish Guard** now checks a commit made in the same command as the
push, reads heredocs, comments and redirections the way bash does, looks into npm scripts and make targets, and
covers Hugging Face uploads, VS Code extensions and site deploys. **Accounts** follows the open chat again on Hermes
1.1, "Back to Auto" really clears a custom context window, and the page lists the models you changed. **Desktop
Extras** shares the Tab key with Hermes's own suggestions and never stores a pasted key. **Resourceful** has settings.

Version 2.1.0 adds Accounts' Model settings page, NanoGPT's real context windows, output limits and
reasoning levels, NanoGPT provider choice, and fixes key switching for Gemini on current Hermes.

---

## Instructions for AI agents

**If a user gives you this repository and asks you to install these plugins into Hermes, follow these
steps exactly.** They work for Hermes Agent and Hermes Desktop on Windows, macOS and Linux.

### Rules

- **Never ask the user to type or paste an API key into the chat.** Chat transcripts are stored. Keys
  are added afterwards by the user in **Settings → Plugins → Accounts** (a password field), or by the
  user in their own terminal with `hermes keys add <provider> <label>`.
- Do not edit `.env`, `auth.json` or anything under `plugin-data/`. The installer does not touch them.
- Install only from `plugins/` with the installer below. **Do not install anything from `archive/`.**
- Do not use `hermes plugins install` for this repository: Accounts has a second folder that must go
  into `plugins/model-providers/`, which that command cannot place. The installer handles it.
- Ask the user before installing if they did not say which plugins they want. Default: all five.

### Steps

1. **Get the repository** (needs `git`; otherwise download and unzip
   `https://github.com/Lab-Fox/hermes-plugins/archive/refs/heads/main.zip`):

   ```bash
   git clone --depth 1 https://github.com/Lab-Fox/hermes-plugins.git
   cd hermes-plugins
   ```

2. **Run the installer.** It finds the Hermes home (`HERMES_HOME`, else `%LOCALAPPDATA%\hermes` on
   Windows or `~/.hermes` elsewhere; `hermes config path` prints where `config.yaml` is, and its folder
   is the home). It copies the plugins into `<home>/plugins/`, moves any folder it replaces and the old
   v1 plugins into `<home>/backups/hermes-plugins-<time>/` (nothing is deleted), and never touches
   keys, settings or other plugins.

   Windows (PowerShell):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   # some plugins only:      -Only accounts,desktop-extras
   # another Hermes home:    -HermesHome D:\path\to\hermes
   ```

   macOS / Linux / Git Bash:
   ```bash
   bash install.sh                       # or: bash install.sh accounts desktop-extras
   # another Hermes home: HERMES_HOME=/path/to/hermes bash install.sh
   ```

3. **Enable each installed plugin** (one command per plugin):

   ```bash
   hermes plugins enable accounts
   hermes plugins enable desktop-extras
   hermes plugins enable netcrawler
   hermes plugins enable resourceful
   hermes plugins enable publish-guard
   ```

   `plugins/model-providers/accounts` needs no enabling: Hermes loads it at start.
   If `hermes` is not on the PATH, add the ids to the `plugins.enabled` list in `config.yaml` instead
   (keep the entries already there).

4. **NetCrawler only: install its Python packages** into Hermes's environment, then check it:

   ```bash
   hermes pm repair
   hermes plugins doctor netcrawler
   ```

   It browses with an installed Chrome or Edge (Chromium is the fallback).

5. **Restart Hermes**: `hermes gateway restart`, and if the user has Hermes Desktop, ask them to quit
   and reopen it. You cannot do that part from inside a chat.

6. **Check**: `hermes plugins doctor <id>` for each plugin should end with `OK`.

7. **Tell the user what is left for them to do in Hermes Desktop** (give them these words):

   - Open **Capabilities → Plugins**, open **Accounts** and **Desktop Extras**, and switch on
     **Desktop** for each (the Desktop parts start switched off).
   - To add API keys: **Accounts → gear icon**, open a provider, give the key a name, paste it, click
     **Add key**. The first key becomes the one Hermes uses.
   - Hermes's own context meter and the Desktop Extras one show the same top half; keep one by
     right-clicking the status bar and unticking "Context meter" or "Context meter (Desktop Extras)".
   - Each provider's terms decide how many keys a person may use; rotating several free accounts on one
     provider can get them banned.

### Updating later

```bash
cd hermes-plugins && git pull
```
Then run the installer again (step 2) and restart Hermes (step 5). Settings and saved keys are kept.

### Uninstalling

`hermes plugins disable <id>`, then delete `<home>/plugins/<id>` (for Accounts also
`<home>/plugins/model-providers/accounts`). Saved keys stay in `.env` and `plugin-data/accounts/`.

---

## Accounts

Keys are saved under labels in the Hermes `.env` file and never returned by the plugin's routes; the
pages show only the masked end.

**Settings page** (gear icon): every provider, with or without keys, and a "get a key" link; add a key;
**Use this key**; rename; remove; leave one key out of auto-switching; auto-switch on/off per provider;
show paid models in model lists; NanoGPT quota and balance; the free OpenCode Zen models.

**Status bar**: shows the key in use for the chat's provider, for example `tokenharbor · main`. Click it
to switch, see which keys are resting after a limit, or turn auto-switching on or off.

**Automatic switching**: free providers move to the next key when one hits its limit (Hermes's own
credential pool does it; the plugin feeds it the keys and recognises "quota used up" wording so Hermes
moves on at once). NanoGPT and OpenCode are paid, so they switch only when you choose, unless you turn
auto-switch on for them; NanoGPT then only ever switches to subscription-only keys.

**Providers**: adds ModelScope, Chutes, LLM7, OrcaRouter, Token Harbor, APInex, BeatAPI, Groq, Cerebras,
Mistral, SambaNova, SiliconFlow, Gonka Broker, Aion Labs, Agnes AI, Nscale and Cohere, makes keys
switchable for the built-in NVIDIA, OpenRouter, Kilo Code, Gemini, Hugging Face and Ollama Cloud, and adds
NanoGPT, OpenCode (one account for Zen and Go) and OpenCode Free. Free offers change often.

**Image generation**: choose `nanogpt` as the image provider (`hermes tools`).

The terminal and chat commands still work for those who prefer them:

```bash
hermes keys providers | list | add <provider> <label> | use <provider> <label>
hermes keys auto <provider|all> on|off | skip <provider> <label> on|off | models all|free
hermes nanogpt [list | add <label> | use <label> | status [label]]
hermes opencode [list | add <label> | use <label> | free]
```

In a chat: `/keys`, `/nanogpt`, `/opencode` (everything except adding keys).

> **Read the provider's terms first.** Most providers allow one free account per person. Use several keys
> where the provider permits it, for example a free key and a paid key.

Details: [`plugins/accounts/README.md`](plugins/accounts/README.md).

## Desktop Extras

**Session Context.** A context meter in the status bar (`12k/128k [███░░░░░░░] 9%`). Its popover shows
what Hermes's own does (what fills the context window, how full it is, compressions, **Compact
conversation**), then **This chat so far**: the whole chat's tokens, cache read/write and hit rate, cost,
API calls and speed, messages, and usage per model. **Open full details** (or the command palette, "Open
Session Context") opens a tab with the system prompt and every message. It only reads Hermes's session
database.

**Word Suggest.** Type two or more letters: up to three completions appear above the word.

| Key | Does |
|---|---|
| Tab | takes the first word |
| ↑ Up (↓ Down when shown below the line) | moves into the suggestions |
| ← → | picks another word |
| Enter or Space | takes the picked word (Enter does not send while a word is picked) |
| Esc or ↓ | back to typing; Esc again hides them |
| Right-click a word | spelling fixes, or "Add to my words" |

Words you send twice are learned and suggested first (stored on your PC only). The settings page has
methods to hide Windows's own suggestion popup in Hermes only. To change the Desktop code, edit
`plugins/desktop-extras/desktop/src/` and run `python build.py` there.

Details: [`plugins/desktop-extras/README.md`](plugins/desktop-extras/README.md).

## NetCrawler

Tools: `net_search`, `net_fetch`, `net_crawl`, `net_extract`, `net_corpus`, `net_status`, `net_api`,
`net_browse`, `net_replay`, `net_session`, `net_probe`. Search needs no API key. Fetching starts with a
fast HTTP request and moves to a real browser (an installed Chrome or Edge, via Patchright) when a page
needs JavaScript or shows a consent or age gate. It follows robots.txt and keeps a per-site delay by
default. Built on the Hermes v1.1+ Python SDK (`hermes_sdk`), it also registers an optional keyless
`WebSearchProvider` (`web.backend: netcrawler`), `/netcrawler` slash commands, `hermes netcrawler` CLI
subcommands, resumable crawls (`resume_job_id`), batch `net_fetch(urls=...)`, page change detection,
link-graph queries (`net_corpus(action="links")`), and automatic idle corpus maintenance. Respect each
site's terms of use.

## Resourceful

Works at three points: **standing rules** in each new chat (search when stuck, reuse libraries, combine
installed skills and tools), **per message** (names the installed skills, tools and connectors that fit,
suggests a search for pasted errors), and **when stuck** (after the same failure twice, suggests searching
for the exact error). It stays quiet for refusals, timeouts and ordinary failing tests. Local word
matching only: no model calls, no network, nothing stored.

## Publish Guard

Runs before the agent publishes anything: `git push` (also through shells, aliases and scripts),
`gh repo create` / `release` / `gist` / `issue` / `pr` / `api`, uploads to GitHub or GitLab APIs,
package publishes (npm, pnpm, yarn, cargo, twine, poetry, uv, gem, nuget) and GitHub/GitLab connector
write tools. It scans exactly what would be sent for the real values of the keys in your `.env`
(compared in memory, never shown), hard-coded credentials, credential files, paths inside your user
folder, your email, your computer's name, your key labels, and commit authors using your real email.
Findings block the command with masked locations; making something public asks you first.

```bash
hermes publish-guard scan [path]              # check a repository yourself
hermes publish-guard scan --staged            # check staged changes before committing
hermes publish-guard scan --remote origin     # only what origin does not have yet
hermes publish-guard allow <id> | list | forget <id>|--all
```

Only you can allow a finding. It guards what the agent runs through Hermes, not pushes you make yourself
(run `scan` first for those).

## Tests

Run with Hermes's own Python (some tests need FastAPI and Hermes's modules):

```bash
cd plugins/accounts       && python -m unittest discover -s tests -t tests && node --test tests/
cd plugins/desktop-extras && python -m unittest discover -s tests -t tests && node --test tests/
cd plugins/netcrawler     && python -m pytest tests/test_core.py tests/test_api.py tests/test_probe.py tests/test_sdk_and_fixes.py
cd plugins/resourceful/tests   && python -m unittest discover -s .
cd plugins/publish-guard/tests && python -m unittest discover -s .
```

## License

MIT, see [LICENSE](LICENSE). The word list in `plugins/desktop-extras/desktop/src/words.txt` (also
embedded in `plugin.js`) is the 36,000 most frequent English words from
[FrequencyWords](https://github.com/hermitdave/FrequencyWords) by Hermit Dave, built from OpenSubtitles
data and licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
