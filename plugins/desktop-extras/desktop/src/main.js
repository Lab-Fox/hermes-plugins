// Desktop Extras: the plugin object. It owns the two feature switches, the Settings → Plugins page and the
// one-time import of the old Word Suggest data. build.py puts this file last in plugin.js, after the
// imports, the word list, engine.mjs, features.mjs and the two feature bodies (sessionContext, wordSuggest).

const PLUGIN_ID = 'desktop-extras'

const FEATURES = {
  sessionContext: {
    label: 'Session Context',
    description: 'A context meter in the status bar like Hermes\'s own, whose popover also shows the whole chat\'s ' +
      'tokens, cache, cost, speed, messages and models, plus a Context tab where you choose what is sent to the AI and read every message.',
    start: scope => sessionContext.start(scope)
  },
  wordSuggest: {
    label: 'Word Suggest',
    description: 'Suggests words at the cursor while typing (Tab takes the first; Up, Left/Right and Enter pick ' +
      'another), offers spelling fixes on right-click and learns your own words. Turning it off also stops the learning.',
    start: scope => wordSuggest.start(scope)
  }
}

// Each switch is stored as "<feature>.enabled" and defaults to on. wordSuggest.enabled is also where the
// old plugin's "enabled" setting is imported to, so someone who had turned Word Suggest off keeps it off.
const switchKey = name => `${name}.enabled`

let pluginCtx = null
const running = new Map() // feature name -> stop()
const switches = atom({ sessionContext: true, wordSuggest: true })

function startFeature(name) {
  if (running.has(name)) return
  const { scope, stop } = createFeatureScope(pluginCtx, error =>
    console.error(`[${PLUGIN_ID}] ${name}: cleanup failed`, error))
  running.set(name, stop)
  try {
    FEATURES[name].start(scope)
  } catch (error) {
    // A feature that fails to start must not take the other one down with it, as a single throwing
    // register() would: undo what it managed to add and leave the other running.
    console.error(`[${PLUGIN_ID}] ${name} failed to start`, error)
    stop()
    running.delete(name)
  }
}

function stopFeature(name) {
  const stop = running.get(name)
  running.delete(name)
  stop?.()
}

function setFeature(name, on) {
  pluginCtx.storage.set(switchKey(name), on)
  switches.set({ ...switches.get(), [name]: on })
  if (on) startFeature(name)
  else stopFeature(name)
}

const CONTEXT_STEPS = [
  'Look at the status bar, bottom right: the meter reads like 12k/128k [███░░░░░░░] 9%.',
  'Click it for the breakdown, Compact conversation, and "This chat so far" (whole-chat tokens, cache, cost, speed, models).',
  '"Open full details" in that popover, or the command palette → "Open Session Context", opens the Context tab: what is sent to the AI, the chat\'s numbers and every message.',
  'In that tab, untick "Send the whole prompt" to make Hermes a plain chatbot, or open Advanced to leave out single parts (tools, skills, memory...). For all chats, or for one.',
  'Hermes\'s own context meter shows the same top half, so keep just one: right-click the status bar and untick "Context meter" (Hermes\'s) or "Context meter (Desktop Extras)" (this one).'
]

function ContextHelp({ on }) {
  return jsxs('div', {
    className: `flex flex-col gap-1 pt-2 text-sm ${on ? '' : 'opacity-60'}`,
    children: [
      jsx('span', { children: 'How to use:' }),
      jsx('ol', {
        className: 'list-decimal space-y-0.5 pl-5 text-xs text-(--ui-text-tertiary)',
        children: CONTEXT_STEPS.map((step, i) => jsx('li', { children: step }, i))
      })
    ]
  })
}

function SettingsPage() {
  const on = useValue(switches)
  return jsxs('div', {
    className: 'flex flex-col',
    children: [
      jsx(ToggleRow, {
        label: FEATURES.sessionContext.label,
        description: FEATURES.sessionContext.description,
        checked: on.sessionContext,
        onChange: value => setFeature('sessionContext', value),
        below: jsx(ContextHelp, { on: on.sessionContext })
      }),
      jsx(ToggleRow, {
        label: FEATURES.wordSuggest.label,
        description: FEATURES.wordSuggest.description,
        checked: on.wordSuggest,
        onChange: value => setFeature('wordSuggest', value),
        // Its own settings stay visible while it is off, so learned words can still be forgotten.
        below: jsx(wordSuggest.Settings, { on: on.wordSuggest })
      })
    ]
  })
}

export default {
  id: PLUGIN_ID,
  name: 'Desktop Extras',
  description: 'Session Context (a context meter with a fuller popover, and a Context tab) and Word Suggest (completion and spelling at the cursor), each with its own switch.',
  register(ctx) {
    pluginCtx = ctx
    // Before reading any Word Suggest setting, so the imported values are the ones it starts with.
    try {
      const imported = importLegacyWordSuggest(ctx.storage, key => window.localStorage.getItem(key))
      if (imported.length) console.info(`[${PLUGIN_ID}] imported Word Suggest data: ${imported.join(', ')}`)
    } catch (error) {
      console.warn(`[${PLUGIN_ID}] could not import the old Word Suggest data`, error)
    }
    wordSuggest.init(ctx.storage)

    const initial = {}
    for (const name of Object.keys(FEATURES)) initial[name] = ctx.storage.get(switchKey(name), true) !== false
    switches.set(initial)

    // Disabling or reloading the plugin runs the host's disposers; stopping the features here as well runs
    // the cleanups the host cannot know about (Word Suggest's restore of the message box attributes, the
    // Context tab). The host then re-runs its own copies of the registration and listener disposers, which
    // is harmless because removing an already-removed contribution or listener does nothing.
    ctx.onDispose(() => {
      for (const name of [...running.keys()]) stopFeature(name)
    })
    for (const name of Object.keys(FEATURES)) if (initial[name]) startFeature(name)

    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Desktop Extras',
      icon: 'extensions',
      render: () => jsx(SettingsPage, {})
    })
  }
}
