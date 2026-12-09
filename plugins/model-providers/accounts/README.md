# Accounts — model-provider half

This folder is the model-provider half of the **accounts** plugin. Hermes
loads model providers with its own loader from `plugins/model-providers/<name>/`,
so the shared key store (`accounts_keystore.py`) and every provider profile
live here; the commands (`hermes keys`, `hermes nanogpt`, `hermes opencode` and
their slash forms), the Desktop key menu and the NanoGPT image backend live in
`plugins/accounts`. See `plugins/accounts/README.md` for the commands, the
store, the migration and the switching defaults.

Every provider profile here puts at least the active key in Hermes's
credential pool (`seed_pool_credentials`). That pool row is what lists the
provider in Hermes's model pickers when its key was saved only through
Accounts. NanoGPT and OpenCode pool just that one key unless auto-switching is
on for them, so Hermes has nothing to rotate to. Gemini is wrapped from
Hermes's `google` provider folder.

| File | What it is |
| --- | --- |
| `__init__.py` | Registers the free-tier providers, NanoGPT, account-aware `opencode-zen` / `opencode-go`, and `opencode-free` |
| `accounts_keystore.py` | The one key store, `<hermes home>/plugin-data/accounts/keys.json` (no key material), the start-up repair (`sync_all`) and the one-time migration |
| `accounts_catalog.py` | Which free-tier providers get switchable keys, their free-model rules, and the two paid ones |
| `accounts_limits.py` | Tells a spent key apart from a momentary throttle, so a spent free key is left at once |
| `accounts_nanogpt.py` | NanoGPT billing kinds, base URL choice, usage and balance checks |
| `accounts_opencode.py` | The OpenCode account shared by `opencode-zen` and `opencode-go` |
| `opencode_free.py` | The OpenCode Zen free-model transport (below) |

# OpenCode Zen free models (`opencode-free`)

This part serves OpenCode Zen's free models to Hermes. Hermes keeps control of
the agent loop and executes tools locally; this part only handles model
discovery and inference transport.

It does **not** run `opencode serve`, ACP, or a tool-execution proxy, and it
does not need an OpenCode account — which account is active is irrelevant here.

## Compatibility and terms notice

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

## Satisfying the free tier

Zen's free tier does not answer an ordinary OpenAI-compatible client: a request
without the OpenCode client's identity is refused with
`429 FreeUsageLimitError` (older builds answered
`403 FreeTierError: OpenCode's free tier can only be used from within
OpenCode`), and the same status is used when the anonymous daily budget is
spent. Four things are required, each verified against the live gateway:

1. **The v2 endpoint.** Free models are served at
   `https://opencode.ai/inference/openai/v1`, not the older `/zen/v1` path.
2. **The client's User-Agent.** `opencode/latest/<version>/cli`. A bare
   `opencode/<version>` is refused, and so is a version the gateway does not
   know; set `OC_FREE_OPENCODE_VERSION` when a newer CLI is installed.
3. **A session id laid out the way OpenCode lays one out** — `ses_` plus
   twelve lowercase hex digits of a complemented millisecond snowflake, then
   fourteen base62 characters — sent as `x-opencode-session` and
   `x-opencode-session-id`, alongside `x-opencode-client: cli` and a
   `x-opencode-project` (`sha1("directory:<cwd>")`). A random or ascending
   prefix is refused; ids do not expire.
4. **The request has to look like the agent it claims to be**: at least one
   tool definition (every tool the plugin puts on the wire carries OpenCode's
   own parameter schema), and OpenCode's environment section —
   `<env>` … `Working directory:` … `</env>` — in the system prompt. The
   plugin prepends OpenCode's harness preamble, environment section included,
   in front of Hermes' own instructions.

Inference is otherwise anonymous (a fixed public bearer value, the word "public"), no account
and no API key. The free tier is one shared budget per address, so it can be
spent by anyone behind the same address and it refills at 00:00 UTC; a `429`
says which of the two cases applies.


## Bidirectional tool translation

Hermes remains the agent runtime: it applies its normal policy and approval
rules, executes tools locally, and returns each result to the model. The plugin
is a bidirectional adapter between OpenCode's tool vocabulary and Hermes':

1. **Hermes → OpenCode:** available native Hermes schemas are exposed under
   their OpenCode-compatible names. Their native duplicates are omitted, while
   unrelated Hermes tools remain available under their native names.
2. **OpenCode → Hermes:** model tool calls are translated back to native Hermes
   names and argument shapes before local dispatch.
3. **Hermes → OpenCode continuation:** recorded native calls are translated
   back to OpenCode names and arguments when conversation history is replayed,
   keeping the model on one consistent vocabulary. Tool results retain their
   call IDs and payloads. Explicit tool choices are translated the same way.

The bidirectional pairs are:

- `bash` ↔ `terminal`
- `edit` ↔ `patch`
- `glob` / `grep` ↔ `search_files`
- `read` ↔ `read_file`
- `skill` ↔ `skill_view`
- `task` ↔ `delegate_task`
- `todowrite` ↔ `todo_list`
- `webfetch` ↔ `web_extract`
- `websearch` ↔ `web_search`
- `write` ↔ `write_file`

An alias is advertised only when its target tool was supplied by Hermes. If the
model calls an unavailable compatibility alias, the request fails
closed—nothing is executed and no success is fabricated. Streamed tool
arguments are buffered until their JSON is complete before translation.

Conversation history is replayed through the same translation, but a
historical call that can no longer be translated—a `write` recorded without
its `path`, say, whose error result is already part of the transcript—is
dropped together with its paired tool result instead of failing every future
request. One malformed record can no longer wedge a session; live model calls
keep failing closed.

The adapters preserve executable intent, not every OpenCode runtime option.
`bash.timeout` is converted from milliseconds to seconds; todo order is
preserved but OpenCode's priority label is discarded; OpenCode `read` directory
listing and image-attachment behavior is not emulated; `webfetch`
formatting/timeout hints and advanced `websearch` crawl hints have no Hermes
equivalent; and OpenCode task metadata is passed to the Hermes subagent as
context while Hermes controls scheduling.

## Install

It ships with the plugin; there is nothing extra to install. List what it finds
and pick one:

```bash
hermes opencode free    # the free models right now, no account needed
hermes model
# Provider: opencode-free
```

The plugin does not install or run the OpenCode CLI, Node.js, npm, or `npx`.
Model discovery and inference use Python's standard-library HTTPS client, so the
same code path works on Linux, macOS, and Windows.

## NanoGPT limits and model settings

`accounts_models.py` holds the model settings store and NanoGPT's catalog. The NanoGPT profile uses it for
`get_model_context_length` (the model's real window, e.g. 1,000,000 for MiniMax M4 and 1,048,576 for
DeepSeek V4.1 Flash), `get_max_tokens` / `implicit_max_output_tokens` (a per-model output budget instead of
one number for every model: NanoGPT skips providers whose output ceiling is below the requested
`max_tokens`, and some models accept far less than 65,536), `supported_reasoning_efforts`,
`build_api_kwargs_extras` (Hermes's effort as `reasoning_effort`) and `build_extra_body` (the chosen
provider as `provider: {order: [...]}` or `{only: [...], allow_fallbacks: false}`). Sampling settings and a
custom max output for other providers are applied by an `llm_request` middleware registered by the
general half. `models_dev_id` is `nano-gpt`.

Google's Gemini now ships as its own plugin (`plugins/google`), loaded after this one; its `gemini`
profile is wrapped for key switching when it registers.

## Model discovery

The plugin intersects OpenCode Zen's live `/v1/models` response with the
OpenCode catalog metadata published by [models.dev](https://models.dev/). It
exposes only live, tool-capable models whose published input/output/cache costs
are all zero, and routes the ones that offer only a Responses transport to
`/responses`. The resulting intersection—not the full upstream responses—is
cached for the gateway process and persisted under the active Hermes profile as
`{"models": [...], "responses": [...]}` (a cache written by an older version, a
plain list, still loads). Each new gateway process queries both endpoints once;
if refresh fails or finds no qualifying model, the plugin uses the last
successful intersection, then the verified entries bundled with it when no cache
exists.

Model availability, pricing, retention, and data-use rules belong to OpenCode
and the underlying provider and can change independently of this repository.

## Verify

From the command half of the plugin (``plugins/accounts``):

```bash
python -m unittest discover -s tests -v
hermes plugins validate ../../accounts --json      # command half
hermes plugins validate . --json                   # this half
```

`hermes plugins doctor .` also verifies runtime discovery, import, and provider
registration (`opencode-free`, the account-aware `opencode-zen` and
`opencode-go`, `nanogpt`, and the free-tier providers).

## License

MIT.
