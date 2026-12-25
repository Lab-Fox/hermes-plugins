# Desktop Extras

Version 2.2.0, by Fox. Two small Hermes Desktop features in one plugin. Each has its own switch, and
turning one off leaves the other running. It replaces two older plugins: **session-context** (1.0) and the
Desktop-only **word-suggest**.

## The features

### Session Context

- **Context meter** in the status bar, matching Hermes's own (`12k/128k [███░░░░░░░] 9%`). Its popover first
  shows what Hermes's does (what fills the context window by category, how full it is, compressions,
  **Compact conversation**), then **This chat so far**: the whole chat's tokens, cache read and write with hit
  rate, cost, API calls and speed, messages, and usage per model, plus **Open full details**. Hermes's meter
  has no slot a plugin can add to, so keep one of the two: right-click the status bar and untick "Context
  meter" (Hermes's) or "Context meter (Desktop Extras)". The command palette has **Open Session Context** too.
- **Context tab**: provider, model, context limit and usage, a token breakdown (input, output, reasoning,
  cache read and write), cost (billed or estimated), API calls, message counts, a per-model breakdown when
  more than one model served the chat, the system prompt, and every stored message, each with its full text
  shown on click. A compressed chat's totals cover all of its segments.

- **What is sent to the AI** (top of the Context tab): **Send the whole prompt** is one tick for everything. Without
  it Hermes is a plain chatbot: the AI gets only the conversation, no system prompt, no tools, no notes. **Advanced**
  lists 16 parts of the system prompt (persona, working rules, project files, skills, memory ...), the tools and the
  notes added to your messages, each with its size, its text and a tick. Choose for **All chats** or **This chat
  only**; a choice for one chat wins, and follows the chat when Hermes compresses it.
  - A change counts from the next message. Nothing in the stored chat changes, so ticking a part brings it back.
  - Without tools, earlier tool calls and results are sent as plain text, because providers refuse them otherwise.
  - Scheduled jobs and subagents always get everything. So do chats on the Codex app-server runtime, which do not pass
    through the hook this uses.
  - With a Claude plan sign-in, one line Claude requires is kept; with a ChatGPT plan sign-in, an empty prompt becomes
    "You are a helpful assistant."
  - If something fails, the request is sent whole and Hermes's log says so.
  - The choice is in `plugin-data/desktop-extras/prompt_control.json`. `messages.db` beside it holds the length and a
    hash of each message you send (never its text), to know where notes begin.

It reads Hermes's own session database through the backend in `dashboard/plugin_api.py`
(`/api/plugins/desktop-extras/session`, `/message` and `/prompt`). It adds no tools and changes nothing stored in
a chat.

### Word Suggest

- **Completion at the cursor**: while you type in the message box, up to three completions appear in a small
  popup above the caret. **Tab** accepts the first, and a click accepts any of them. Like the Windows
  suggestion bar, **Up** moves into the suggestions (Down when they show below the line), **Left/Right** pick
  one, **Enter** or **Space** takes it (Enter does not send while a word is picked), and **Esc** goes back
  to typing. It only runs when the caret is at the end of the draft, however long the message is, and
  follows the caret when the box or the chat scrolls. It skips slash commands, `@` references, paths and
  numbers.
- **Next to Hermes's own grey text**: Hermes can show the rest of an earlier message in grey, which Tab takes
  too. While it does, Tab takes the grey text and the words are one **Up** away; the settings page can give Tab
  to the first word instead (Right arrow or End still takes the grey text).
- **Spelling fixes**: right-click a misspelled word in the message box for corrections, or for **Add "word"
  to my words**, which also teaches Hermes's own spell checker so the underline goes. Hermes has fixes of its own
  when Windows knows the language; the settings page can turn these off if you see both.
- **Your own words**: a word that is not in the dictionary and that you send twice (a name, a model id) is
  learned and suggested first. Anything that looks like a key, token or id is never stored. Learned words stay on this PC, in the app's local storage.
- **Hiding the Windows suggestion popup**: Windows draws its own popup, which cannot type into Hermes's
  message box. The plugin can tell Windows the box is a different kind of field (`inputmode` url, email or
  numeric), which Windows leaves alone. Which method works depends on the Windows version, so the settings
  page lets you try each one. Windows settings are not changed, and the box gets its original attributes
  back when the feature is turned off.

## The switches

**Settings → Plugins → Desktop Extras** has:

| Switch | Default | When off |
|---|---|---|
| Session Context | on | The chip and the palette command are removed, and an open Context tab closes. A prompt choice you made stays in force. |
| Word Suggest | on | The popup, the Tab key handler, the spelling menu and the learning all stop. The message box gets its original attributes back. |

Under the Word Suggest switch are its settings: how many words it has learned, with **Forget them**, and the
**Method** buttons for hiding the Windows popup (`url`, `email`, `numeric`, `Off`). These stay usable while
the feature is off.

The switches are saved with the plugin's storage, under `hermes.plugin.desktop-extras.sessionContext.enabled`
and `hermes.plugin.desktop-extras.wordSuggest.enabled`. Disabling the whole plugin in **Capabilities →
Plugins** turns off both features.

## Installing

1. Put this folder at `<hermes home>/plugins/desktop-extras/`.
2. Enable it for the profile (`plugins.enabled` must list `desktop-extras`; `hermes plugins` can do it). The
   Session Context backend is only loaded once the plugin is enabled. Restart Hermes so the routes mount.
3. In Hermes Desktop, turn on **Desktop Extras** under **Capabilities → Plugins**. The Desktop half of a
   plugin package starts off until you turn it on.
4. Remove the old `plugins/session-context` and `desktop-plugins/word-suggest`. With both old and new
   installed, you get two chips and two Tab handlers.

### Moving from word-suggest

The first time Desktop Extras loads, it copies the old plugin's learned words (`learned`), its on/off setting
(`enabled`, which becomes the Word Suggest switch) and its popup method (`blockMode`) from the old storage
keys (`hermes.plugin.word-suggest.*`). It copies a value only if the new key is still empty, and it leaves
the old keys in place. It does this once: words the old plugin learns afterwards are not copied.

## Layout

```
plugin.yaml, __init__.py      agent half: registers prompt control
prompt_control.py             which prompt parts are sent: naming them, the saved choice, rewriting requests
dashboard/manifest.json       declares the backend; its "name" sets the /api/plugins/desktop-extras/ prefix
dashboard/plugin_api.py       Session Context backend (read-only) and the prompt choice
dashboard/dist/index.js       stub: the web dashboard gets no page
desktop/plugin.js             GENERATED Desktop half; do not edit
desktop/src/build.py          joins the sources below into desktop/plugin.js
desktop/src/main.js           plugin object: switches, settings page, data import
desktop/src/features.mjs      per-feature registration scopes and the word-suggest import (tested)
desktop/src/session-context.js, word-suggest.js    the two features
desktop/src/engine.mjs, words.txt                   Word Suggest's engine and dictionary (tested)
tests/                        test_api.py (backend), engine.test.mjs and desktop.test.mjs (Desktop)
```

Hermes Desktop loads `desktop/plugin.js` as a single file that can import only `@hermes/plugin-sdk`, `react`
and `react/jsx-runtime`. So after editing anything in `desktop/src/`, rebuild and check:

```
python desktop/src/build.py
node --input-type=module --check < desktop/plugin.js
node --test tests/
```

Backend tests need Hermes's own Python (FastAPI and the storage interface). The test points `HERMES_HOME`
at a throwaway folder itself. Run it from a folder outside the Hermes home:

```
HERMES_DISABLE_LAZY_INSTALLS=1 <hermes venv>/python -m unittest discover -s <this folder>/tests
```

It looks upward for a `hermes-agent` source folder. Set `HERMES_AGENT_SRC` if yours is somewhere else.

## Attribution

Word Suggest's dictionary (`desktop/src/words.txt`, embedded in `desktop/plugin.js`) is the 36,000 most
frequent English words from the [FrequencyWords](https://github.com/hermitdave/FrequencyWords) project by
Hermit Dave, built from OpenSubtitles, licensed
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
