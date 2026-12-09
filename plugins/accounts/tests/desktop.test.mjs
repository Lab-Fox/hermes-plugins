// The Accounts Desktop half (desktop/plugin.js): the status-bar menu and the Settings → Plugins page.
// Run from the plugin folder:  node --test tests/
// The three modules plugin.js may import are replaced by stand-ins; jsx builds plain {type, props} trees and
// `expand` calls the function components, so a test can find a button and call its handler.
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'

const PLUGIN = new URL('../desktop/plugin.js', import.meta.url)
const STUB_DIR = mkdtempSync(join(tmpdir(), 'accounts-stubs-'))

const STUBS = {
  '@hermes/plugin-sdk': `
    export const host = { state: {}, notify: m => globalThis.__notes.push(m), notifyError: e => globalThis.__notes.push(e) }
    export const useValue = store => store?.get?.()
    export const useQuery = () => ({ data: globalThis.__data, refetch: () => {} })
    export const useQueryClient = () => ({ setQueryData: () => {}, invalidateQueries: q => globalThis.__invalidated.push(q.queryKey) })
    export const Button = 'Button', Input = 'Input', Switch = 'Switch', ToggleRow = 'ToggleRow'
    export const DropdownMenu = 'DropdownMenu', DropdownMenuContent = 'DropdownMenuContent', DropdownMenuItem = 'DropdownMenuItem'
    export const DropdownMenuSeparator = 'DropdownMenuSeparator', DropdownMenuTrigger = 'DropdownMenuTrigger'
  `,
  // globalThis.__openAll turns every `false` initial state to true: every card open, every add form shown.
  react: 'export const useState = v => [v === false && globalThis.__openAll ? true : v, () => {}]; export const useEffect = () => {}',
  'react/jsx-runtime': 'export const jsx = (type, props) => ({ type, props }); export const jsxs = jsx'
}

async function loadPlugin() {
  let source = readFileSync(PLUGIN, 'utf8')
  for (const [spec, code] of Object.entries(STUBS)) {
    const file = join(STUB_DIR, `${spec.replace(/[^a-z]/gi, '_')}.mjs`)
    writeFileSync(file, code)
    source = source.replace(`from '${spec}'`, `from '${pathToFileURL(file).href}'`)
  }
  const file = join(STUB_DIR, `plugin-${Math.random().toString(36).slice(2)}.mjs`)
  writeFileSync(file, source)
  return (await import(pathToFileURL(file).href)).default
}

/** Every element of a rendered tree, function components called. */
function expand(node, out = []) {
  if (Array.isArray(node)) { node.forEach(n => expand(n, out)); return out }
  if (!node || typeof node !== 'object') return out
  if (typeof node.type === 'function') return expand(node.type(node.props || {}), out)
  out.push(node)
  expand(node.props?.children, out)
  return out
}

const text = node => {
  if (node == null || node === false) return ''
  if (typeof node !== 'object') return String(node)
  if (Array.isArray(node)) return node.map(text).join('')
  return text(node.props?.children)
}

function fakeCtx() {
  const calls = []
  const ctx = {
    contributions: [],
    settingsPages: [],
    calls,
    rest: async (path, init) => { calls.push({ path, body: init?.body }); return { message: 'ok', providers: [] } },
    register: c => { ctx.contributions.push(c); return () => {} },
    registerSettingsPage: page => { ctx.settingsPages.push(page); return () => {} }
  }
  return ctx
}

const DATA = {
  show_paid: false,
  providers: [
    { name: 'groq', label: 'groq', auto: true, manual: false, using: 'a', note: 'Free tier', signup: '',
      keys: [{ label: 'a', masked: '…aaaa', active: true, skip: false, resting: false },
             { label: 'b', masked: '…bbbb', active: false, skip: false, resting: false }] },
    { name: 'nanogpt', label: 'NanoGPT', auto: false, manual: true, using: 'sub', note: 'Paid', signup: 'https://nano-gpt.com',
      keys: [{ label: 'sub', masked: '…cccc', active: true, skip: false, resting: false, kind: 'subscription only' }] },
    { name: 'cerebras', label: 'Cerebras', auto: true, manual: false, using: '', note: 'Free tier', signup: 'https://cloud.cerebras.ai', keys: [] }
  ]
}

async function page() {
  globalThis.__notes = []
  globalThis.__invalidated = []
  globalThis.__data = DATA
  const plugin = await loadPlugin()
  const ctx = fakeCtx()
  plugin.register(ctx)
  return { ctx, nodes: expand(ctx.settingsPages[0].render()) }
}

const buttons = (nodes, label) => nodes.filter(n => n.type === 'Button' && text(n) === label)

test('registers the status-bar menu and a Settings → Plugins page', async () => {
  const { ctx } = await page()
  assert.deepEqual(ctx.contributions.map(c => [c.id, c.area]), [['menu', 'statusBar.right']])
  assert.equal(ctx.settingsPages.length, 1)
  assert.equal(ctx.settingsPages[0].title, 'Accounts')
})

test('the page explains how to use it and lists providers with and without keys', async () => {
  const { nodes } = await page()
  const all = nodes.map(text).join('\n')
  assert.match(all, /How to use/)
  assert.match(all, /No terminal needed/)
  assert.match(all, /Your providers/)
  assert.match(all, /Add a key for another provider/)
  assert.match(all, /2 keys · using a · auto-switch on/)
  assert.match(all, /no key yet/)
})

test('switching, the quota check and the model-list switch call the backend', async () => {
  const { ctx, nodes } = await page()
  buttons(nodes, 'Use this key')[0].props.onClick()
  assert.deepEqual(ctx.calls.at(-1), { path: '/settings/use', body: { provider: 'groq', label: 'b' } })
  buttons(nodes, 'Check quota')[0].props.onClick()
  assert.deepEqual(ctx.calls.at(-1), { path: '/nanogpt/check', body: { provider: 'nanogpt', label: 'sub' } })
  nodes.find(n => n.type === 'ToggleRow').props.onChange(true)
  assert.deepEqual(ctx.calls.at(-1), { path: '/models', body: { mode: 'all' } })
  const autoSwitch = nodes.find(n => n.type === 'Switch')
  autoSwitch.props.onCheckedChange(false)
  assert.deepEqual(ctx.calls.at(-1), { path: '/settings/auto', body: { provider: 'groq', on: false } })
})

test('every card offers an add form with a password field; it posts the provider and the NanoGPT kind', async () => {
  globalThis.__openAll = true
  try {
    const { ctx, nodes } = await page()
    const fields = nodes.filter(n => n.type === 'Input' && n.props.type === 'password')
    assert.equal(fields.length, 3)
    for (const field of fields) {
      assert.equal(field.props.autoComplete, 'off')
      assert.equal(field.props.value, '') // the page never holds a key it was not just given
    }
    const add = buttons(nodes, 'Add key')
    assert.equal(add.length, 3)
    assert.ok(add.every(b => b.props.disabled)) // no name and no key typed yet
    add[1].props.onClick() // NanoGPT's card
    assert.deepEqual(ctx.calls.at(-1), { path: '/add', body: { provider: 'nanogpt', label: '', secret: '', kind: 'detect' } })
    assert.ok(buttons(nodes, 'Subscription only').length === 1) // the billing choice shows for NanoGPT only
  } finally {
    globalThis.__openAll = false
  }
})

test('a change made on the page refreshes the chat model picker, so a first key shows its provider at once', async () => {
  const { nodes } = await page()
  const use = buttons(nodes, 'Use this key')
  assert.ok(use.length > 0)
  await use[0].props.onClick()
  await new Promise(resolve => setImmediate(resolve))
  assert.ok(globalThis.__invalidated.some(key => JSON.stringify(key) === '["model-options"]'))
})
