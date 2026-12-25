// Run from the plugin folder:  node --test tests/
//
// The feature switches and the Word Suggest data import. The first tests call features.mjs directly. The
// last ones load the GENERATED desktop/plugin.js with stand-ins for the three modules it imports and a fake
// ctx, so they also catch a build that forgot a name or mis-wired a feature. Rebuild (desktop/src/build.py)
// before running them after a source change.
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

import { createFeatureScope, importLegacyWordSuggest, LEGACY_PREFIX } from '../desktop/src/features.mjs'

// ── a fake host ────────────────────────────────────────────────────────────────

/** ctx.storage as the app implements it: JSON under "hermes.plugin.<id>.<key>" in one localStorage. */
function fakeStorage(local, id = 'desktop-extras') {
  const key = k => `hermes.plugin.${id}.${k}`
  return {
    get(k, fallback) {
      const raw = local.getItem(key(k))
      if (raw === null) return fallback
      try { return JSON.parse(raw) } catch { return fallback }
    },
    set: (k, v) => local.setItem(key(k), JSON.stringify(v)),
    remove: k => local.removeItem(key(k))
  }
}

function fakeLocalStorage(seed = {}) {
  const map = new Map(Object.entries(seed))
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => void map.set(k, String(v)),
    removeItem: k => void map.delete(k),
    map
  }
}

/** A ctx whose registrations behave like the app's registry: keyed by id, disposer removes by id. */
function fakeCtx(local) {
  const contributions = new Map()
  const listeners = new Set()
  const hostDisposers = []
  const settingsPages = []
  const tracked = dispose => { hostDisposers.push(dispose); return dispose }
  const add = c => { contributions.set(c.id, c); return () => contributions.delete(c.id) }
  return {
    contributions, listeners, settingsPages,
    unload: () => hostDisposers.splice(0).forEach(d => d()),
    rest: async path => ({ path }),
    storage: fakeStorage(local),
    register: c => tracked(add(c)),
    registerMany: cs => { const ds = cs.map(add); return tracked(() => ds.forEach(d => d())) },
    registerSettingsPage: page => { settingsPages.push(page); return tracked(() => settingsPages.splice(settingsPages.indexOf(page), 1)) },
    addEventListener: (target, type, listener) => {
      const entry = { target, type, listener }
      listeners.add(entry)
      return tracked(() => listeners.delete(entry))
    },
    setTimeout: (fn, ms) => { const id = setTimeout(fn, ms); return tracked(() => clearTimeout(id)) },
    onDispose: fn => void tracked(fn)
  }
}

// ── features.mjs ───────────────────────────────────────────────────────────────

test('a feature scope stops only its own registrations, each once', () => {
  const ctx = fakeCtx(fakeLocalStorage())
  const a = createFeatureScope(ctx)
  const b = createFeatureScope(ctx)
  a.scope.registerMany([{ id: 'a1' }, { id: 'a2' }])
  a.scope.addEventListener({}, 'input', () => {})
  let cleaned = 0
  a.scope.onDispose(() => cleaned++)
  b.scope.register({ id: 'b1' })
  a.stop()
  assert.deepEqual([...ctx.contributions.keys()], ['b1'])
  assert.equal(ctx.listeners.size, 0)
  assert.equal(cleaned, 1)
  // Switched on again under the same ids: a second stop() of the old round must not remove the new one.
  const again = createFeatureScope(ctx)
  again.scope.register({ id: 'a1' })
  a.stop()
  assert.equal(cleaned, 1)
  assert.ok(ctx.contributions.has('a1'))
})

test('fired timers leave the scope, so a timer per keystroke does not pile up', async () => {
  const { scope, size } = createFeatureScope(fakeCtx(fakeLocalStorage()))
  let fired = 0
  for (let i = 0; i < 20; i++) scope.setTimeout(() => fired++, 1)
  await new Promise(resolve => setTimeout(resolve, 30))
  assert.equal(fired, 20)
  assert.equal(size(), 0)
})

test('a throwing cleanup does not stop the others', () => {
  const errors = []
  const { scope, stop } = createFeatureScope(fakeCtx(fakeLocalStorage()), e => errors.push(e))
  let ran = false
  scope.onDispose(() => { ran = true })
  scope.onDispose(() => { throw new Error('boom') })
  stop()
  assert.equal(ran, true)
  assert.equal(errors.length, 1)
})

test('the old Word Suggest data is copied once, into empty keys only, and the old keys stay', () => {
  const local = fakeLocalStorage({
    [`${LEGACY_PREFIX}learned`]: JSON.stringify({ NanoGPT: 3 }),
    [`${LEGACY_PREFIX}enabled`]: 'false',
    [`${LEGACY_PREFIX}blockMode`]: JSON.stringify('email')
  })
  const storage = fakeStorage(local)
  storage.set('wordSuggest.blockMode', 'numeric') // chosen under 2.0 already: must win
  assert.deepEqual(importLegacyWordSuggest(storage, local.getItem), ['learned', 'enabled'])
  assert.deepEqual(storage.get('wordSuggest.learned', null), { NanoGPT: 3 })
  assert.equal(storage.get('wordSuggest.enabled', null), false)
  assert.equal(storage.get('wordSuggest.blockMode', null), 'numeric')
  assert.equal(local.getItem(`${LEGACY_PREFIX}learned`), JSON.stringify({ NanoGPT: 3 }))

  // One time only: later words in the old namespace are not copied over the new ones.
  storage.set('wordSuggest.learned', {})
  local.setItem(`${LEGACY_PREFIX}learned`, JSON.stringify({ Other: 2 }))
  assert.deepEqual(importLegacyWordSuggest(storage, local.getItem), [])
  assert.deepEqual(storage.get('wordSuggest.learned', null), {})
})

test('an empty learned map counts as empty; unreadable storage imports nothing', () => {
  const local = fakeLocalStorage({ [`${LEGACY_PREFIX}learned`]: JSON.stringify({ Hermes: 2 }) })
  const storage = fakeStorage(local)
  storage.set('wordSuggest.learned', {})
  assert.deepEqual(importLegacyWordSuggest(storage, local.getItem), ['learned'])

  const blocked = fakeStorage(fakeLocalStorage())
  assert.deepEqual(importLegacyWordSuggest(blocked, () => { throw new Error('denied') }), [])
})

// ── the generated plugin.js ────────────────────────────────────────────────────

const PLUGIN = new URL('../desktop/plugin.js', import.meta.url)
const STUB_DIR = mkdtempSync(join(tmpdir(), 'desktop-extras-stubs-'))

// Stand-ins for the only three modules plugin.js may import. jsx returns plain {type, props} trees, so a
// test can call a component and click a button by calling its handler.
const STUBS = {
  '@hermes/plugin-sdk': `
    export const atom = value => ({ get: () => value, set: next => { value = next } })
    export const useValue = store => store.get()
    export const useQuery = () => ({ isLoading: true }), useQueryClient = () => ({ setQueryData: () => {}, invalidateQueries: () => {} })
    export const host = { state: {}, composer: {}, notify: () => {}, openWorkspace: () => () => {} }
    export const Button = 'Button', CopyButton = 'CopyButton', ScrollArea = 'ScrollArea', ToggleRow = 'ToggleRow'
  `,
  react: 'export const useState = v => [v, () => {}]; export const useEffect = () => {}',
  'react/jsx-runtime': 'export const jsx = (type, props) => ({ type, props }); export const jsxs = jsx'
}

let loads = 0
/** A fresh copy of plugin.js (its own module state) with the three imports pointed at the stand-ins. */
async function loadPlugin() {
  let source = readFileSync(PLUGIN, 'utf8')
  for (const [spec, code] of Object.entries(STUBS)) {
    const file = join(STUB_DIR, `${spec.replace(/[^a-z]/gi, '_')}.mjs`)
    writeFileSync(file, code)
    source = source.replace(`from '${spec}'`, `from '${pathToFileURL(file).href}'`)
  }
  const file = join(STUB_DIR, `plugin-${++loads}.mjs`)
  writeFileSync(file, source)
  return (await import(pathToFileURL(file).href)).default
}

function boot(seed = {}) {
  const local = fakeLocalStorage(seed)
  globalThis.window = { localStorage: local }
  globalThis.document = {}
  return { local, ctx: fakeCtx(local) }
}

const ids = ctx => [...ctx.contributions.keys()].sort()
const CONTEXT = ['context-meter', 'context-open']
const WORDS_IDS = ['words-learn', 'words-spelling']

/** The ToggleRow for `label` on the plugin's settings page, as rendered now. */
function toggle(ctx, label) {
  const page = ctx.settingsPages[0].render()
  const rows = page.type(page.props).props.children
  return rows.find(row => row.type === 'ToggleRow' && row.props.label === label).props
}

test('plugin.js: both features on by default, one settings page', async () => {
  const plugin = await loadPlugin()
  const { ctx } = boot()
  plugin.register(ctx)
  assert.equal(plugin.id, 'desktop-extras')
  assert.deepEqual(ids(ctx), [...CONTEXT, ...WORDS_IDS].sort())
  assert.equal(ctx.listeners.size, 6)
  assert.equal(ctx.settingsPages.length, 1)
  assert.equal(toggle(ctx, 'Session Context').checked, true)
  assert.equal(toggle(ctx, 'Word Suggest').checked, true)
})

test('plugin.js: the context meter is a status-bar popover like Hermes\'s own meter', async () => {
  const plugin = await loadPlugin()
  const { ctx } = boot()
  plugin.register(ctx)
  const meter = ctx.contributions.get('context-meter')
  assert.equal(meter.area, 'statusBar.right')
  assert.equal(meter.render, undefined, 'a data item, so the status bar draws it with its own popover chrome')
  assert.equal(meter.data.variant, 'menu')
  assert.equal(typeof meter.data.menuContent, 'function')
  assert.ok(meter.data.label && meter.data.detail, 'live label and bar')
  assert.match(meter.data.toggleLabel, /Context meter/)
})

test('plugin.js: each switch removes and restores only its own feature, and is saved', async () => {
  const plugin = await loadPlugin()
  const { ctx, local } = boot()
  plugin.register(ctx)

  toggle(ctx, 'Word Suggest').onChange(false)
  assert.deepEqual(ids(ctx), CONTEXT)
  assert.equal(ctx.listeners.size, 0)
  assert.equal(local.getItem('hermes.plugin.desktop-extras.wordSuggest.enabled'), 'false')
  assert.equal(toggle(ctx, 'Word Suggest').checked, false)

  toggle(ctx, 'Session Context').onChange(false)
  assert.deepEqual(ids(ctx), [])

  toggle(ctx, 'Word Suggest').onChange(true)
  assert.deepEqual(ids(ctx), WORDS_IDS)
  assert.equal(ctx.listeners.size, 6)
  assert.equal(local.getItem('hermes.plugin.desktop-extras.sessionContext.enabled'), 'false')

  // Unloading the plugin clears everything, including what a feature registered after a re-start.
  ctx.unload()
  assert.deepEqual(ids(ctx), [])
  assert.equal(ctx.listeners.size, 0)
})

test('plugin.js: a switch saved off stays off at the next load', async () => {
  const { ctx } = boot({ 'hermes.plugin.desktop-extras.sessionContext.enabled': 'false' })
  ;(await loadPlugin()).register(ctx)
  assert.deepEqual(ids(ctx), WORDS_IDS)
})

test('plugin.js: imports the old Word Suggest data before starting, and uses it', async () => {
  const { ctx, local } = boot({
    [`${LEGACY_PREFIX}learned`]: JSON.stringify({ deepseek: 2 }),
    [`${LEGACY_PREFIX}enabled`]: 'false'
  })
  ;(await loadPlugin()).register(ctx)
  // The old "enabled: false" became the Word Suggest switch.
  assert.deepEqual(ids(ctx), CONTEXT)
  assert.deepEqual(JSON.parse(local.getItem('hermes.plugin.desktop-extras.wordSuggest.learned')), { deepseek: 2 })
  assert.ok(local.getItem(`${LEGACY_PREFIX}learned`), 'old keys are kept')

  // The learned words reached the engine: the settings section counts them while the feature is off.
  const below = toggle(ctx, 'Word Suggest').below
  const section = below.type(below.props)
  const text = JSON.stringify(section)
  assert.match(text, /1 of your own words learned/)
})

test('plugin.js: the spelling menu offers fixes and learns words through ctx.storage', async () => {
  const { ctx, local } = boot()
  ;(await loadPlugin()).register(ctx)
  const items = ctx.contributions.get('words-spelling').data.items({ word: 'recieve' })
  assert.equal(items[0].label, 'receive')
  items.at(-1).onSelect()
  assert.deepEqual(JSON.parse(local.getItem('hermes.plugin.desktop-extras.wordSuggest.learned')), { recieve: 2 })

  const draft = { text: 'ask NanoGPT about NanoGPT' }
  assert.equal(ctx.contributions.get('words-learn').data.handler(draft), draft)
})

test('plugin.js: words come from what you typed, not from a note another plugin added for the agent', async () => {
  const { ctx, local } = boot()
  ;(await loadPlugin()).register(ctx)
  const send = ctx.contributions.get('words-learn').data.handler
  for (let i = 0; i < 2; i++) send({ text: 'ask NanoGPT\n[note: use Zorbletron]', userText: 'ask NanoGPT' })
  assert.deepEqual(JSON.parse(local.getItem('hermes.plugin.desktop-extras.wordSuggest.learned')), { NanoGPT: 2 })
})

test('plugin.js: keys stored by an older version are removed from both storages', async () => {
  const key = ['Zk39fjQ2', 'mv81LxP0'].join('')
  const { ctx, local } = boot({
    'hermes.plugin.desktop-extras.wordSuggest.learned': JSON.stringify({ [key]: 1, NanoGPT: 3 }),
    'hermes.plugin.desktop-extras.wordSuggest.importedLegacy': 'true',
    'hermes.plugin.word-suggest.learned': JSON.stringify({ [key]: 1, Qwen: 2 })
  })
  ;(await loadPlugin()).register(ctx)
  assert.deepEqual(JSON.parse(local.getItem('hermes.plugin.desktop-extras.wordSuggest.learned')), { NanoGPT: 3 })
  assert.deepEqual(JSON.parse(local.getItem('hermes.plugin.word-suggest.learned')), { Qwen: 2 })
})

test('plugin.js: spelling fixes can be turned off, and "Add to my words" stays', async () => {
  const { ctx } = boot({ 'hermes.plugin.desktop-extras.wordSuggest.spellingFixes': 'false' })
  ;(await loadPlugin()).register(ctx)
  const items = ctx.contributions.get('words-spelling').data.items({ word: 'recieve' })
  assert.deepEqual(items.map(item => item.label), ['Add "recieve" to my words'])
})

test('plugin.js: the Context tab opens before the first message, and the build has the prompt checklist', async () => {
  const { ctx } = boot()
  ;(await loadPlugin()).register(ctx)
  const source = readFileSync(PLUGIN, 'utf8')
  assert.match(source, /Send the whole prompt/)
  assert.match(source, /useQueryClient/)
  assert.ok(ctx.contributions.get('context-open').data.run)
})
