# Accounts

Every API key Hermes can switch between, in one plugin: save several keys per
provider under labels, choose which one Hermes starts with, and see or switch
them from the terminal, from chat, or from the Hermes Desktop status bar.

Version 2.0.0 replaces seven plugins: `provider-keys`, `free-providers`,
`nanogpt-accounts`, `nanogpt` (provider), `opencode-accounts` (both halves) and
`nanogpt-image`. Provider ids, display names, env var names and model ids are
the same as before, so `model.provider` and delegation routes in `config.yaml`
keep working.

The plugin has two folders, because Hermes loads model providers with its own
loader from `plugins/model-providers/<name>/`:

| Folder | Kind | What it holds |
| --- | --- | --- |
| `plugins/accounts` | standalone (`accounts`) | the commands, the Desktop key menu (`desktop/plugin.js` + `dashboard/plugin_api.py`), the NanoGPT image backend, the tests |
| `plugins/model-providers/accounts` | model-provider | the key store, the provider profiles, the OpenCode free-model transport |

## Providers

* **Free-tier providers** Hermes does not ship: ModelScope, Chutes, LLM7,
  OrcaRouter, Token Harbor, APInex, BeatAPI, Groq, Cerebras, Mistral,
  SambaNova, SiliconFlow, Gonka Broker, Aion Labs, Agnes AI, Nscale, Cohere.
* **Built-in providers with switchable keys**: NVIDIA, OpenRouter, Kilo Code,
  Gemini, Hugging Face, Ollama Cloud. Their own profiles are kept; only the
  key lookup changes.
* **NanoGPT** (`nanogpt`): subscription and Pay As You Go keys.
* **OpenCode** (`opencode`): one account (one OpenCode Console API key) serves
  both `opencode-zen` and `opencode-go`, so switching it switches both.
* **OpenCode Free** (`opencode-free`, alias `oc-free`): Zen's free models, no
  account needed (see the notice below).

`hermes keys providers` lists them all with what each offers.

## Commands

Keys are never accepted in chat: `add`, `remove` and `rename` only work in a
terminal (a chat transcript would keep the key).

### `hermes keys` / `/keys` (every provider)

| Command | What it does |
| --- | --- |
| `hermes keys` / `/keys` | Saved keys per provider; `*` marks the one Hermes starts with |
| `hermes keys providers` / `/keys providers` | Every provider with switchable keys |
| `hermes keys add <provider> <label>` | Save a key (prompts for it, hidden; `--api-key` passes it instead). Terminal only |
| `hermes keys use <provider> <label>` / `/keys use ...` | Make a key the one Hermes starts with |
| `hermes keys auto <provider or all> on/off` / `/keys auto ...` | Moving to the next key on a limit (see below) |
| `hermes keys skip <provider> <label> [on/off]` / `/keys skip ...` | Leave one key out of auto-switching (used only when picked) |
| `hermes keys models all/free` / `/keys models ...` | Show paid models in model lists, or only free ones (default) |
| `hermes keys rename <provider> <old> <new>` | Rename a key. Terminal only |
| `hermes keys remove <provider> <label>` | Forget a key. Terminal only |

`<provider>` also accepts `nanogpt` / `nano-gpt` and `opencode` /
`opencode-zen` / `opencode-go`.

### `hermes nanogpt` / `/nanogpt` (as before)

`list`, `use <label>`, `status [label]` (subscription quota, Pay As You Go
balance, where the next request would be billed), and in a terminal
`add <label> [--kind subscription|paygo|mixed]` (prompts for the key),
`rename <old> <new>`, `remove <label>`. The kind is detected from NanoGPT when
not given; a subscription-only key lists the subscription catalogue only.

### `hermes opencode` / `/opencode` (as before)

`list`, `use <label>`, `free` (the Zen free models right now), and in a
terminal `add <label>` (prompts for the key), `rename <old> <new>`, `remove <label>`.

### Desktop

**Settings → Plugins → Accounts** (the gear icon on the plugin's card) does everything the commands do,
without a terminal: every provider is listed, with or without keys; add a key (name it, paste it into a
password field), make another key the one Hermes starts with, rename, remove, leave a key out of
auto-switching, turn auto-switching on or off per provider, show paid models in model lists, check a
NanoGPT key's quota and balance, and list the free OpenCode Zen models. The key goes from the field to
`.env` through the backend (`POST /api/plugins/accounts/add`) and is never sent back; the page shows only
the masked end. Nothing contacts a provider unless clicked, except NanoGPT's billing check when a key is
added with "Detect" (the same check `hermes nanogpt add` runs).

A key menu in the status bar shows the key in use for the chat's provider
(OpenCode chats show the shared `opencode` account), switches with a click,
shows keys Hermes is resting after a limit, and has the auto-switch toggle per
provider. NanoGPT keys show their billing kind. The Desktop half ships
disabled; turn it on under Capabilities > Plugins.

## Switching: automatic per provider

| Provider | Auto-switch on a limit by default | Why |
| --- | --- | --- |
| Free-tier and built-in providers | **on** | free keys run out; the next one carries on |
| `nanogpt` | **off** | paid; the old plugin was manual-only by design |
| `opencode` (`opencode-zen` + `opencode-go`) | **off** | paid; the old plugin was manual-only by design |

* `/keys auto all on` never turns the paid providers on; it says they stayed
  manual. Only naming one does: `/keys auto nanogpt on`, or the toggle in the
  Desktop menu.
* While NanoGPT is manual, Hermes's credential pool for it stays empty, so it
  cannot rotate keys: a subscription key that runs out of quota fails loudly
  instead of silently spending a Pay As You Go balance.
* If you do turn NanoGPT on, Hermes only ever switches **to** keys whose kind
  is `subscription` (subscription-only keys cannot spend a balance). Pay As You
  Go, mixed and undetected keys are used only when you pick them.
* Free providers: a key that is out of allowance is left at once instead of
  being retried after a long wait (`accounts_limits.py`).
* A switch applies to new chats straight away, and to the next message in a
  Desktop or messaging chat. A terminal chat that is already open keeps its key
  until restarted.

## The key store

`<hermes home>/plugin-data/accounts/keys.json` records labels, which env var
each label points at, the active label, the auto and skip flags, and the
NanoGPT kind. It never holds key material: secrets stay in `<hermes home>/.env`
under the env var names they always had (`GROQ_API_KEY_A`,
`NANOGPT_API_KEY_SUB`, `OPENCODE_API_KEY_WORK`, and the built-in
`NANOGPT_API_KEY`, `OPENCODE_ZEN_API_KEY`, ... when those were adopted).
Nothing renames or rewrites an existing `.env` entry; removing a key deletes
only an env var the plugin created for it.

For the free-tier providers, Hermes's own env var (`GROQ_API_KEY`,
`OPENROUTER_API_KEY`, ...) is kept holding the active key, because Hermes
checks it to list the provider in model pickers.

## Migration from the old plugins

The first time the store is read and `keys.json` does not exist, it is built
from whichever of these exist:

* `plugin-data/provider-keys/keys.json` (every provider section, `show_paid`)
* `plugin-data/nanogpt-accounts/accounts.json` (becomes the `nanogpt` section)
* `plugin-data/opencode-accounts/accounts.json` (becomes the `opencode` section)

Labels, active choices, auto/skip flags, NanoGPT kinds and env var names are
kept. The old files are never modified or deleted (they are the backup) and
`.env` is not touched. It runs once: an existing `keys.json` is never
overwritten. To redo it, delete `keys.json` while Hermes is stopped.

## NanoGPT image generation

The image backend that was the `nanogpt-image` plugin is registered by this
plugin (`hermes tools` > Image Generation > NanoGPT). Its key is read as
before: `NANOGPT_IMAGE_API_KEY` first (a subscription-billed key keeps images
on the plan's image quota), then `NANOGPT_API_KEY`, then
`HERMES_CUSTOM_NANOGPT_API_KEY`. Model choice is unchanged (`model` argument,
`NANOGPT_IMAGE_MODEL`, `image_gen.nanogpt.model`, `image_gen.model`, then
`cyberrealistic-xl`).

## OpenCode free models

`opencode-free` serves Zen's free models; Hermes keeps the agent loop and runs
tools locally. How the transport satisfies the free tier, the tool translation
and model discovery are described in
`plugins/model-providers/accounts/README.md`.

### Compatibility and terms notice

This project is independent, unofficial, and not affiliated with or endorsed by
OpenCode. It is intended for a user's own internal use on systems they control.
It does not grant access to OpenCode Zen or any model, and it is not legal
advice.

OpenCode's [Zen documentation](https://opencode.ai/docs/zen/) describes Zen as
usable with other coding agents. That general interoperability statement is not
an authorization for every client, authentication method, workload, or use
case: Zen's free models are served only to requests that carry the OpenCode
client's own wire identity, as described below, and the plugin reproduces that
identity because there is no documented way for another client to ask for the
free tier. Whether that is within your terms with OpenCode is your call to make;
the plugin states what it does so the decision is an informed one.

Free-model labels describe pricing, not permission or privacy. Some free,
trial, and contributor models may use prompts or completions for model
improvement or may prohibit confidential data. Check the current Zen model
notice before every use and never send secrets or regulated data unless the
applicable terms expressly allow it.

## Tests

From this folder:

```bash
python -m unittest discover -s tests -v
hermes plugins validate . --json
hermes plugins validate ../model-providers/accounts --json
```

The tests stub Hermes's home, `.env`, credential pools and network; they never
touch a real Hermes home or call a provider.

## License

MIT.
