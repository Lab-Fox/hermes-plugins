// Accounts — a status-bar menu to see and switch the API key a provider starts with, and a page under
// Settings → Plugins → Accounts that does everything the `hermes keys` / `hermes nanogpt` /
// `hermes opencode` commands do (add, switch, rename, remove, auto-switch, quota check).
// Disk plugin: plain ESM, no JSX. Talks to dashboard/plugin_api.py. Key material only ever travels one
// way: from the "Add a key" field to the backend, which stores it in .env and never sends it back.
// Lists the free-tier providers and the paid accounts (NanoGPT, OpenCode). The paid ones come
// back with `manual: true`: their auto-switch stays off unless the user turns it on.
import {
  host, useValue, useQuery, useQueryClient,
  Button, Input, Switch, ToggleRow,
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger
} from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'accounts'
// Hermes Desktop's query key for the model picker's provider list (apps/desktop/src/app/contrib/wiring.tsx).
const MODEL_OPTIONS = ['model-options']
let rest = null

const clock = seconds => new Date(seconds * 1000).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })

function keyNote(key) {
  if (key.resting) return key.until ? `limited until ${clock(key.until)}` : `limited${key.since ? ` since ${clock(key.since)}` : ''}`
  if (key.skip) return 'manual only'
  // NanoGPT keys carry their billing kind: which key can spend the balance matters when switching.
  const masked = key.kind ? `${key.kind} · ${key.masked}` : key.masked
  return key.active ? `starts first · ${masked}` : masked
}

function KeyRows({ provider, onUse }) {
  return provider.keys.map(key =>
    jsxs(DropdownMenuItem, {
      onSelect: () => onUse(provider.name, key.label),
      className: 'flex items-center gap-2',
      children: [
        jsx('span', { className: 'w-3 shrink-0 text-(--ui-accent)', children: key.label === provider.using ? '●' : '' }),
        jsx('span', { className: `min-w-0 flex-1 truncate ${key.resting ? 'text-(--ui-text-tertiary)' : ''}`, children: key.label }),
        jsx('span', { className: 'shrink-0 pl-4 text-[0.6875rem] text-(--ui-text-tertiary)', children: keyNote(key) })
      ]
    }, `${provider.name}:${key.label}`)
  )
}

const heading = text => jsx('div', { className: 'px-2 py-1 text-[0.6875rem] text-(--ui-text-tertiary)', children: text })

const title = provider => provider.label || provider.name

function autoText(provider) {
  if (provider.auto) return 'Auto-switch on a limit: on (click to turn off)'
  // Paid providers are manual by design; say so, so "off" does not read as a fault.
  return provider.manual
    ? 'Auto-switch on a limit: off — paid, switched by hand (click to turn on)'
    : 'Auto-switch on a limit: off (click to turn on)'
}

function KeyMenu() {
  const sid = useValue(host.state.focusedStoredSessionId)
  const profile = useValue(host.state.profile) || ''
  const busy = useValue(host.state.busy)
  const client = useQueryClient()
  const [other, setOther] = useState('')
  const queryKey = [ID, 'state', profile, sid || '']
  const query = useQuery({
    queryKey,
    queryFn: () => rest(`/state?session=${encodeURIComponent(sid || '')}`),
    refetchInterval: 30000
  })
  // A turn that just ended may have moved to another key: show it.
  useEffect(() => { if (!busy) query.refetch() }, [busy])

  const data = query.data
  if (!data || !data.providers.length) return null
  const current = data.providers.find(p => p.name === data.current) || null
  const shown = data.providers.find(p => p.name === other) || current
  const limited = current ? current.keys.filter(k => k.resting).length : 0

  const post = async (path, body) => {
    try {
      const next = await rest(path, { method: 'POST', body })
      client.setQueryData(queryKey, old => ({ ...old, providers: next.providers, now: next.now }))
      client.invalidateQueries({ queryKey: MODEL_OPTIONS })
      host.notify({ kind: 'info', message: next.message })
    } catch (error) {
      host.notifyError(error, 'Could not change the key')
    }
  }

  return jsxs(DropdownMenu, {
    onOpenChange: open => { if (open) { setOther(''); query.refetch() } },
    children: [
      jsx(DropdownMenuTrigger, {
        asChild: true,
        children: jsxs('button', {
          type: 'button',
          title: 'API key in use for this provider. Click to switch.',
          className: 'inline-flex items-center gap-1 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-(--ui-text-secondary)',
          children: [
            current ? `${title(current)} · ${current.using || (current.none_chosen ? 'no key chosen' : 'all keys limited')}` : 'keys',
            limited > 0 && jsx('span', { className: 'text-(--ui-accent)', children: ` (${limited} limited)` })
          ]
        })
      }),
      jsxs(DropdownMenuContent, {
        align: 'end',
        className: 'max-h-[70vh] min-w-64 overflow-y-auto',
        children: [
          shown
            ? jsxs('div', {
                children: [
                  heading(`${title(shown)} — ● is the key in use; click one to switch to it`),
                  jsx(KeyRows, { provider: shown, onUse: (provider, label) => post('/use', { provider, label }) }),
                  jsx(DropdownMenuSeparator, {}),
                  jsx(DropdownMenuItem, {
                    onSelect: () => post('/auto', { provider: shown.name, on: !shown.auto }),
                    children: autoText(shown)
                  }),
                  shown.name === 'nanogpt' && shown.using && jsx(DropdownMenuItem, {
                    onSelect: () => post('/nanogpt/check', { provider: 'nanogpt', label: shown.using }),
                    children: `Check NanoGPT quota (${shown.using})`
                  })
                ]
              })
            : heading('This chat\'s provider has no saved keys'),
          data.providers.length > (shown ? 1 : 0) && jsx(DropdownMenuSeparator, {}),
          data.providers.length > (shown ? 1 : 0) && heading('Other providers'),
          ...data.providers
            .filter(p => p !== shown)
            .map(p =>
              jsxs(DropdownMenuItem, {
                // Keep the menu open and show that provider's keys instead.
                onSelect: event => { event.preventDefault(); setOther(p.name) },
                className: 'flex items-center gap-2',
                children: [
                  jsx('span', { className: 'min-w-0 flex-1 truncate', children: title(p) }),
                  jsx('span', {
                    className: 'shrink-0 pl-4 text-[0.6875rem] text-(--ui-text-tertiary)',
                    children: `${p.using || (p.none_chosen ? 'no key chosen' : 'all limited')} · ${p.keys.length} key${p.keys.length === 1 ? '' : 's'}`
                  })
                ]
              }, p.name)
            ),
          typeof host.navigate === 'function' && jsx(DropdownMenuSeparator, {}),
          typeof host.navigate === 'function' && jsx(DropdownMenuItem, {
            onSelect: () => host.navigate('/settings?tab=plugins&plugin=accounts&ppage=models'),
            children: 'Model settings…'
          }),
          typeof host.navigate === 'function' && jsx(DropdownMenuItem, {
            onSelect: () => host.navigate('/settings?tab=plugins&plugin=accounts'),
            children: 'Manage API keys…'
          })
        ]
      })
    ]
  })
}

// ── Settings → Plugins → Accounts ─────────────────────────────────────────────

const SETTINGS_KEY = [ID, 'settings']
const small = 'text-xs text-(--ui-text-tertiary)'
const NANOGPT_KINDS = [
  ['detect', 'Detect', 'Asks NanoGPT once what this key can be billed to'],
  ['subscription', 'Subscription only', 'The key can only spend the subscription'],
  ['paygo', 'Pay As You Go', 'No subscription: the balance is spent'],
  ['mixed', 'Subscription, then balance', 'Subscription first, the balance when it runs out']
]

/** POSTs to the backend, refreshes the page and the status-bar menu, and says what happened. */
function useAction(profile = '') {
  const client = useQueryClient()
  const [pending, setPending] = useState('')
  const run = async (tag, path, body, { quiet = false } = {}) => {
    setPending(tag)
    try {
      const next = await rest(path, { method: 'POST', body })
      if (next.providers) client.setQueryData([...SETTINGS_KEY, profile], old => ({ ...old, ...next }))
      client.invalidateQueries({ queryKey: [ID, 'state'] })
      // The chat's model picker: a provider whose first key was just added (or last removed) appears or goes.
      client.invalidateQueries({ queryKey: MODEL_OPTIONS })
      if (!quiet) host.notify({ kind: 'info', message: next.message })
      return next
    } catch (error) {
      host.notifyError(error, 'Accounts: that did not work')
      return null
    } finally {
      setPending('')
    }
  }
  return { run, pending }
}

function keyStatus(key, provider) {
  const parts = []
  if (key.active) parts.push('starts first')
  if (key.label === provider.using && !key.active) parts.push('in use now')
  if (key.kind) parts.push(key.kind)
  if (key.resting) parts.push(key.until ? `limited until ${clock(key.until)}` : 'limited')
  if (key.skip) parts.push('left out of auto-switch')
  return parts.join(' · ')
}

function KeyRow({ provider, keyInfo, action }) {
  const [mode, setMode] = useState('') // '' | 'rename' | 'remove'
  const [name, setName] = useState(keyInfo.label)
  const busy = action.pending !== ''
  const tag = what => `${provider.name}:${keyInfo.label}:${what}`
  const body = { provider: provider.name, label: keyInfo.label }

  if (mode === 'rename') {
    const save = async () => {
      if (await action.run(tag('rename'), '/rename', { provider: provider.name, old: keyInfo.label, new: name })) setMode('')
    }
    return jsxs('div', {
      className: 'flex items-center gap-2 py-1.5',
      children: [
        jsx(Input, {
          value: name, autoFocus: true, className: 'h-7 max-w-56',
          onChange: e => setName(e.target.value),
          onKeyDown: e => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setMode('') }
        }),
        jsx(Button, { size: 'sm', disabled: busy || !name.trim(), onClick: save, children: 'Save name' }),
        jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => { setName(keyInfo.label); setMode('') }, children: 'Cancel' })
      ]
    })
  }

  if (mode === 'remove') {
    return jsxs('div', {
      className: 'flex flex-wrap items-center gap-2 py-1.5 text-sm',
      children: [
        jsx('span', { children: `Remove "${keyInfo.label}"? Hermes forgets this key (it is deleted from .env).` }),
        jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => setMode(''), children: 'Cancel' }),
        jsx(Button, {
          size: 'sm', variant: 'destructive', disabled: busy,
          onClick: async () => { if (await action.run(tag('remove'), '/remove', body)) setMode('') },
          children: 'Remove'
        })
      ]
    })
  }

  return jsxs('div', {
    className: 'flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5',
    children: [
      jsx('span', {
        className: 'w-3 shrink-0 text-(--ui-accent)',
        title: 'The key Hermes uses now',
        children: keyInfo.label === provider.using ? '●' : ''
      }),
      jsxs('span', {
        className: 'min-w-0 flex-1',
        children: [
          jsx('span', { className: `text-sm ${keyInfo.resting ? 'text-(--ui-text-tertiary)' : ''}`, children: keyInfo.label }),
          jsx('span', { className: `ml-2 font-mono ${small}`, children: keyInfo.masked }),
          jsx('span', { className: `ml-2 ${small}`, children: keyStatus(keyInfo, provider) })
        ]
      }),
      jsxs('span', {
        className: 'flex flex-wrap gap-1',
        children: [
          !keyInfo.active && jsx(Button, {
            size: 'sm', variant: 'outline', disabled: busy,
            title: 'Make this the key Hermes starts with',
            onClick: () => action.run(tag('use'), '/settings/use', body),
            children: 'Use this key'
          }),
          provider.name === 'nanogpt' && jsx(Button, {
            size: 'sm', variant: 'ghost', disabled: busy,
            title: 'Asks NanoGPT for this key\'s subscription quota and balance (read-only)',
            onClick: () => action.run(tag('check'), '/nanogpt/check', body, { quiet: true })
              .then(next => next && action.onReport?.(next.message)),
            children: action.pending === tag('check') ? 'Checking…' : 'Check quota'
          }),
          provider.keys.length > 1 && jsx(Button, {
            size: 'sm', variant: 'ghost', disabled: busy,
            title: keyInfo.skip ? 'Let auto-switch move to this key again' : 'Auto-switch never moves to this key; it is used only when you pick it',
            onClick: () => action.run(tag('skip'), '/skip', { ...body, on: !keyInfo.skip }),
            children: keyInfo.skip ? 'Include in auto-switch' : 'Skip in auto-switch'
          }),
          jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => setMode('rename'), children: 'Rename' }),
          jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => setMode('remove'), children: 'Remove' })
        ]
      })
    ]
  })
}

function AddKey({ provider, action }) {
  const [label, setLabel] = useState('')
  const [secret, setSecret] = useState('')
  const [kind, setKind] = useState('detect')
  const busy = action.pending !== ''
  const save = async () => {
    const done = await action.run(`${provider.name}:add`, '/add', { provider: provider.name, label, secret, kind })
    // The field is emptied either way once sent: the key is not kept in the page.
    setSecret('')
    if (done) { setLabel(''); setKind('detect') }
  }
  return jsxs('div', {
    className: 'flex flex-col gap-2 pt-2',
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-2',
        children: [
          jsx(Input, {
            value: label, placeholder: 'Name for it, e.g. main', className: 'h-8 w-44',
            onChange: e => setLabel(e.target.value)
          }),
          jsx(Input, {
            value: secret, type: 'password', placeholder: 'Paste the API key', className: 'h-8 min-w-48 flex-1',
            autoComplete: 'off', spellCheck: false,
            onChange: e => setSecret(e.target.value),
            onKeyDown: e => { if (e.key === 'Enter' && label.trim() && secret.trim()) save() }
          }),
          jsx(Button, {
            size: 'sm', disabled: busy || !label.trim() || !secret.trim(), onClick: save,
            children: action.pending === `${provider.name}:add` ? 'Saving…' : 'Add key'
          })
        ]
      }),
      provider.name === 'nanogpt' && jsxs('div', {
        className: 'flex flex-wrap items-center gap-1',
        children: [
          jsx('span', { className: `mr-1 ${small}`, children: 'Billed to:' }),
          ...NANOGPT_KINDS.map(([value, text, hint]) => jsx(Button, {
            size: 'sm', variant: kind === value ? 'default' : 'outline', title: hint,
            onClick: () => setKind(value), children: text
          }, value))
        ]
      }),
      jsx('span', {
        className: small,
        children: 'Saved in Hermes\'s .env on this PC, like `hermes keys add`. Only the masked end is ever shown again.' +
          (provider.keys.length ? '' : ' The first key you add is the one Hermes starts with.')
      })
    ]
  })
}

function ProviderCard({ provider, action, startOpen }) {
  const [open, setOpen] = useState(startOpen)
  const [report, setReport] = useState('')
  const [adding, setAdding] = useState(false)
  const busy = action.pending !== ''
  const withReport = { ...action, onReport: setReport }
  const count = provider.keys.length

  return jsxs('div', {
    className: 'rounded-lg border border-(--ui-stroke-tertiary) px-3 py-2',
    children: [
      jsxs('button', {
        type: 'button',
        className: 'flex w-full items-center gap-2 text-left',
        onClick: () => setOpen(!open),
        children: [
          jsx('span', { className: `w-3 ${small}`, children: open ? '▾' : '▸' }),
          jsx('span', { className: 'text-sm font-medium', children: provider.label }),
          jsx('span', {
            className: `ml-auto truncate pl-3 ${small}`,
            children: count
              ? `${count} key${count === 1 ? '' : 's'} · using ${provider.using || (provider.none_chosen ? 'none: pick a key with Use this key' : 'none (all limited)')}${provider.auto ? ' · auto-switch on' : ''}`
              : 'no key yet'
          })
        ]
      }),
      open && jsxs('div', {
        className: 'flex flex-col gap-1 pt-2 pl-5',
        children: [
          jsxs('span', {
            className: small,
            children: [
              provider.note,
              provider.signup && ' · ',
              provider.signup && jsx('a', {
                href: provider.signup, target: '_blank', rel: 'noreferrer',
                className: 'underline hover:text-(--ui-text-secondary)', children: 'get a key'
              })
            ]
          }),
          count > 0 && jsxs('label', {
            className: 'flex items-center gap-2 py-1.5 text-sm',
            children: [
              jsx(Switch, {
                checked: provider.auto, disabled: busy,
                onCheckedChange: on => action.run(`${provider.name}:auto`, '/settings/auto', { provider: provider.name, on })
              }),
              jsx('span', { children: 'Move to the next key when one hits its limit' }),
              provider.manual && jsx('span', {
                className: small,
                children: provider.name === 'nanogpt'
                  ? '(paid: off by default; when on, only subscription-only keys are switched to)'
                  : '(paid: off by default)'
              })
            ]
          }),
          ...provider.keys.map(k => jsx(KeyRow, { provider, keyInfo: k, action: withReport }, k.label)),
          report && jsx('pre', {
            className: 'mt-1 whitespace-pre-wrap rounded bg-(--ui-stroke-tertiary)/40 p-2 text-xs',
            children: report
          }),
          provider.name === 'opencode' && jsx('div', {
            children: jsx(Button, {
              size: 'sm', variant: 'ghost', disabled: busy,
              title: 'Lists the free OpenCode Zen models (needs no account; no key is sent)',
              onClick: async () => {
                try { setReport((await rest('/opencode/free')).message) } catch (error) { host.notifyError(error, 'Could not list them') }
              },
              children: 'Show free Zen models'
            })
          }),
          count > 0 && !adding
            ? jsx('div', { children: jsx(Button, { size: 'sm', variant: 'outline', onClick: () => setAdding(true), children: '+ Add another key' }) })
            : jsx(AddKey, { provider, action })
        ]
      })
    ]
  })
}

function HowTo() {
  const steps = [
    'Open a provider below and add its API key: give it a name, paste the key, Add key. No terminal needed.',
    '"Starts first" is the key Hermes uses; ● marks the one in use right now. "Use this key" switches. During a chat the key menu in the status bar (bottom right) switches too.',
    'Free providers move to the next key on their own when one hits its limit. NanoGPT and OpenCode are paid, so they only switch when you choose, unless you turn auto-switch on for them.',
    'New chats pick up a change at once, and so does the next message in a Desktop chat.'
  ]
  return jsxs('div', {
    className: 'flex flex-col gap-1 rounded-lg bg-(--ui-stroke-tertiary)/30 p-3 text-sm',
    children: [
      jsx('span', { className: 'font-medium', children: 'How to use' }),
      jsx('ol', {
        className: 'list-decimal space-y-0.5 pl-5 text-(--ui-text-secondary)',
        children: steps.map((s, i) => jsx('li', { children: s }, i))
      })
    ]
  })
}

function SettingsPage() {
  const profile = useValue(host.state.profile) || ''
  const query = useQuery({ queryKey: [...SETTINGS_KEY, profile], queryFn: () => rest('/settings') })
  const action = useAction(profile)
  const [filter, setFilter] = useState('')
  const data = query.data

  if (query.error) return jsx('p', { className: 'py-4 text-sm', children: `Could not load the accounts (${query.error.message || query.error}). Restart Hermes if the plugin was just updated.` })
  if (!data) return jsx('p', { className: `py-4 ${small}`, children: 'Loading…' })

  const needle = filter.trim().toLowerCase()
  const match = p => !needle || p.name.includes(needle) || p.label.toLowerCase().includes(needle)
  const withKeys = data.providers.filter(p => p.keys.length && match(p))
  const others = data.providers.filter(p => !p.keys.length && match(p))

  return jsxs('div', {
    className: 'flex flex-col gap-4 py-2',
    children: [
      jsx(HowTo, {}),
      jsx(ToggleRow, {
        label: 'Show paid models in model lists',
        description: 'Off: providers that mix free and paid models list only the free ones.',
        checked: !!data.show_paid,
        onChange: on => action.run('models', '/models', { mode: on ? 'all' : 'free' })
      }),
      jsx(Input, {
        value: filter, placeholder: 'Find a provider…', className: 'h-8 max-w-72',
        onChange: e => setFilter(e.target.value)
      }),
      jsx('span', { className: 'text-sm font-medium', children: 'Your providers' }),
      withKeys.length
        ? jsx('div', { className: 'flex flex-col gap-2', children: withKeys.map(p => jsx(ProviderCard, { provider: p, action, startOpen: withKeys.length <= 3 }, p.name)) })
        : jsx('span', { className: small, children: needle ? 'None match.' : 'No keys saved yet: add one below.' }),
      jsx('span', { className: 'pt-2 text-sm font-medium', children: 'Add a key for another provider' }),
      jsx('div', { className: 'flex flex-col gap-2', children: others.map(p => jsx(ProviderCard, { provider: p, action, startOpen: false }, p.name)) }),
      jsx('span', {
        className: `pt-2 ${small}`,
        children: 'The same things work from a terminal (hermes keys, hermes nanogpt, hermes opencode) and in a chat (/keys, /nanogpt, /opencode), except adding keys, which never goes through a chat.'
      })
    ]
  })
}

// ── Settings → Plugins → Accounts → Model settings ──────────────────────────────────────────────
// Context window and max output (Auto or a number), the NanoGPT provider (Auto or one provider), and an
// Advanced section of sampling settings that stay "Default" (nothing sent) until set. Talks to the
// /model-settings routes; a custom context window is saved in Hermes's own model_overrides.

const MODEL_SETTINGS = [ID, 'model-settings']
const num = n => (typeof n === 'number' ? n.toLocaleString() : '—')
const per = n => (typeof n === 'number' ? `$${n < 1 ? n.toFixed(3) : n.toFixed(2)}` : '—')

const FIELD_TEXT = {
  temperature: ['Temperature', 'Higher is more varied, lower more focused. Some models ignore it or fix it at 1.'],
  top_p: ['Top P', 'Only the likeliest words whose chances add up to this are kept. 1 keeps all.'],
  top_k: ['Top K', 'Only the K likeliest words are kept. Not every model or API supports it.'],
  min_p: ['Min P', 'Drops words far less likely than the top choice.'],
  presence_penalty: ['Presence penalty', 'Above 0 nudges toward new topics.'],
  frequency_penalty: ['Frequency penalty', 'Above 0 discourages repeating the same words.'],
  repetition_penalty: ['Repetition penalty', 'Repeat control used by many open models; 1 is off.'],
  seed: ['Seed', 'The same seed and settings give more repeatable answers, where the model supports it.']
}

function Choice({ options, value, onChange, disabled }) {
  return jsx('div', {
    className: 'flex flex-wrap gap-1',
    children: options.map(([key, text, hint]) => jsx(Button, {
      size: 'sm', variant: value === key ? 'default' : 'outline', title: hint, disabled,
      onClick: () => onChange(key), children: text
    }, key))
  })
}

function Card({ title: heading, children, right }) {
  return jsxs('div', {
    className: 'flex flex-col gap-2 rounded-lg border border-(--ui-stroke-tertiary) px-3 py-2.5',
    children: [
      jsxs('div', { className: 'flex items-center gap-2', children: [jsx('span', { className: 'text-sm font-medium', children: heading }), right && jsx('span', { className: `ml-auto ${small}`, children: right })] }),
      children
    ]
  })
}

function TokenSetting({ label, autoText, mode, setMode, value, setValue, note, disabled }) {
  return jsxs('div', {
    className: 'flex flex-col gap-1',
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-2',
        children: [
          jsx('span', { className: 'w-28 text-sm', children: label }),
          jsx(Choice, { value: mode, onChange: setMode, disabled, options: [['auto', 'Auto', 'Recommended: follows the model'], ['custom', 'Custom', 'Set a number of tokens']] }),
          mode === 'custom'
            ? jsx(Input, { type: 'number', min: 256, step: 1024, value, placeholder: 'tokens', className: 'h-8 w-36', disabled, onChange: e => setValue(e.target.value) })
            : jsx('span', { className: small, children: autoText })
        ]
      }),
      note && jsx('span', { className: `pl-30 ${small}`, children: note })
    ]
  })
}

function ProviderPicker({ data, routing, setRouting, disabled }) {
  const [list, setList] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const chosen = routing?.id || ''
  const load = async refresh => {
    setLoading(true); setError('')
    try { setList(await rest(`/nanogpt/providers?model=${encodeURIComponent(data.model)}${refresh ? '&refresh=true' : ''}`)) } catch (e) { setError(e.message || String(e)) } finally { setLoading(false) }
  }
  useEffect(() => { setList(null); setError('') }, [data.model])
  const subOnly = data.nanogpt?.active_key_kind === 'subscription'
  return jsxs(Card, {
    title: 'NanoGPT provider',
    right: chosen ? `pinned: ${chosen}` : 'Auto',
    children: [
      jsx(Choice, {
        value: chosen ? 'pick' : 'auto', disabled,
        onChange: v => { if (v === 'auto') setRouting(null); else if (!list) load(false) },
        options: [['auto', 'Auto (recommended)', 'NanoGPT picks the provider; a subscription keeps covering included models'], ['pick', 'Choose a provider…', 'Lists who serves this model, with prices']]
      }),
      jsx('span', {
        className: `text-xs ${chosen || list ? 'text-(--ui-accent)' : 'text-(--ui-text-tertiary)'}`,
        children: 'Choosing a provider is always billed pay-as-you-go at that provider\'s price (NanoGPT adds a small markup), even for models your subscription covers. Auto sends nothing and lets NanoGPT choose.'
      }),
      subOnly && (chosen || list) && jsx('span', { className: 'text-xs text-(--ui-accent)', children: 'Your NanoGPT key in use is subscription-only: it has no balance to pay for a chosen provider, so those requests will fail.' }),
      loading && jsx('span', { className: small, children: 'Asking NanoGPT who serves this model…' }),
      error && jsx('span', { className: 'text-xs text-(--ui-accent)', children: error }),
      list && !list.supported && jsx('span', { className: small, children: 'NanoGPT runs this model on a fixed route: choosing a provider has no effect for it.' }),
      list && list.supported && jsxs('div', {
        className: 'flex flex-col gap-1',
        children: [
          jsx('span', { className: small, children: `Auto price: ${per(list.default_input_per_m)} in / ${per(list.default_output_per_m)} out per million tokens.` }),
          ...list.providers.map(p => jsxs('button', {
            type: 'button', disabled: disabled || !p.available,
            onClick: () => setRouting({ id: p.id, strict: !!routing?.strict }),
            className: `flex flex-wrap items-center gap-x-3 rounded border px-2 py-1 text-left text-xs ${chosen === p.id ? 'border-(--ui-accent)' : 'border-(--ui-stroke-tertiary)'} ${p.available ? '' : 'opacity-50'}`,
            children: [
              jsx('span', { className: 'w-28 font-medium text-sm', children: p.id }),
              jsx('span', { children: `${per(p.input_per_m)} / ${per(p.output_per_m)} per M` }),
              p.context && jsx('span', { children: `context ${num(p.context)}` }),
              p.max_output && jsx('span', { children: `output ${num(p.max_output)}` }),
              p.tps && jsx('span', { children: `${Math.round(p.tps)} tok/s` }),
              typeof p.uptime === 'number' && jsx('span', { children: `${p.uptime.toFixed(1)}% up` }),
              p.quantization && jsx('span', { children: p.quantization }),
              !p.available && jsx('span', { children: 'unavailable' })
            ]
          }, p.id)),
          jsx('div', { children: jsx(Button, { size: 'xs', variant: 'ghost', disabled: loading, onClick: () => load(true), children: 'Refresh list' }) })
        ]
      }),
      chosen && jsxs('label', {
        className: 'flex items-center gap-2 text-sm',
        children: [
          jsx(Switch, { checked: !!routing?.strict, disabled, onCheckedChange: on => setRouting({ id: chosen, strict: on }) }),
          jsx('span', { children: `Only ${chosen}: fail instead of moving to another provider` })
        ]
      })
    ]
  })
}

const SAMPLING_PRESETS = [
  ['Balanced', { temperature: '0.6', top_p: '0.9' }, 'Balanced accuracy and variety'],
  ['Creative', { temperature: '0.9', top_p: '0.95' }, 'More varied phrasing and ideas'],
  ['Deterministic', { temperature: '0', seed: '42' }, 'Most repeatable output where supported'],
  ['All Default', {}, 'Clear all sampling overrides']
]

function Advanced({ fields, sampling, setSampling, disabled, scope }) {
  const [open, setOpen] = useState(Object.keys(sampling).length > 0)
  const count = Object.values(sampling).filter(v => v !== '' && v != null).length
  return jsxs('div', {
    className: 'rounded-lg border border-(--ui-stroke-tertiary) px-3 py-2',
    children: [
      jsxs('button', {
        type: 'button', className: 'flex w-full items-center gap-2 text-left', onClick: () => setOpen(!open),
        children: [
          jsx('span', { className: `w-3 ${small}`, children: open ? '▾' : '▸' }),
          jsx('span', { className: 'text-sm font-medium', children: 'Advanced' }),
          jsx('span', { className: `ml-auto ${small}`, children: count ? `${count} set` : 'all Default' })
        ]
      }),
      open && jsxs('div', {
        className: 'flex flex-col gap-2 pt-2 pl-5',
        children: [
          jsx('span', { className: small, children: 'Default sends nothing: the model\'s own default applies, which is right most of the time. ' + (scope === 'default' ? 'Values set here are skipped for models known to refuse a temperature.' : 'Values set for this model win over All models.') }),
          jsxs('div', {
            className: 'flex flex-wrap items-center gap-1.5',
            children: [
              jsx('span', { className: small, children: 'Presets:' }),
              ...SAMPLING_PRESETS.map(([label, values, hint]) => jsx(Button, {
                size: 'xs', variant: 'outline', disabled, title: hint,
                onClick: () => setSampling({ ...values }),
                children: label
              }, label))
            ]
          }),
          ...fields.map(f => {
            const [label, hint] = FIELD_TEXT[f.name] || [f.name, '']
            const value = sampling[f.name] ?? ''
            return jsxs('div', {
              className: 'flex flex-wrap items-center gap-2',
              children: [
                jsx('span', { className: 'w-36 text-sm', title: hint, children: label }),
                jsx(Input, {
                  type: 'number', min: f.low, max: f.high, step: f.whole ? 1 : 0.05, value, placeholder: 'Default',
                  className: 'h-8 w-28', disabled, onChange: e => setSampling({ ...sampling, [f.name]: e.target.value })
                }),
                value !== '' && jsx(Button, { size: 'xs', variant: 'ghost', disabled, onClick: () => setSampling({ ...sampling, [f.name]: '' }), children: 'Default' }),
                jsx('span', { className: small, children: `${hint} (${f.low}–${f.high})` })
              ]
            }, f.name)
          })
        ]
      })
    ]
  })
}

function modelLine(data) {
  const d = data.detected || {}
  const bits = []
  if (d.context) bits.push(`${num(d.context)} context (${d.context_source})`)
  if (d.model_max_output) bits.push(`up to ${num(d.model_max_output)} output`)
  if (data.provider === 'nanogpt' && typeof d.subscription === 'boolean') bits.push(d.subscription ? 'included in the subscription' : 'pay-as-you-go only')
  if (d.reasoning_efforts?.length) bits.push(`reasoning: ${d.reasoning_efforts.join(', ')}`)
  if (d.pricing?.prompt != null) bits.push(`$${d.pricing.prompt} in / $${d.pricing.completion ?? '?'} out per M`)
  return bits.join(' · ')
}

const summary = row => [
  row.context_window && `context ${num(row.context_window)}`,
  row.max_output && `output ${num(row.max_output)}`,
  row.nanogpt_provider && `provider ${row.nanogpt_provider.id}${row.nanogpt_provider.strict ? ' only' : ''}`,
  ...Object.entries(row.sampling || {}).map(([name, value]) => `${(FIELD_TEXT[name] || [name])[0].toLowerCase()} ${value}`)
].filter(Boolean).join(' · ')

/** Every model with settings of its own, so a value set weeks ago is not forgotten. */
function Customised({ rows, shown, onOpen, onReset, disabled }) {
  if (!rows?.length) return null
  return jsx(Card, {
    title: 'Models you changed',
    right: String(rows.length),
    children: rows.map(row => {
      const open = shown.provider === row.provider && shown.model === row.model
      return jsxs('div', {
        className: 'flex flex-wrap items-center gap-2 text-xs',
        children: [
          jsx('span', { className: 'text-sm', children: row.model }),
          jsx('span', { className: small, children: `${row.provider} · ${summary(row)}` }),
          jsxs('span', {
            className: 'ml-auto flex gap-1',
            children: [
              !open && jsx(Button, { size: 'xs', variant: 'ghost', disabled, onClick: () => onOpen(row), children: 'Open' }),
              jsx(Button, { size: 'xs', variant: 'ghost', disabled, title: 'Back to Auto and Default for this model', onClick: () => onReset(row), children: 'Reset' })
            ]
          })
        ]
      }, `${row.provider}|${row.model}`)
    })
  })
}

function ModelSettingsPage() {
  const sid = useValue(host.state.focusedStoredSessionId)
  const profile = useValue(host.state.profile) || ''
  const liveModel = useValue(host.state.model) || ''
  const client = useQueryClient()
  const [pick, setPick] = useState({ provider: '', model: '' })
  const [scope, setScope] = useState('model')
  useEffect(() => { setPick({ provider: '', model: '' }) }, [profile])
  const queryKey = [...MODEL_SETTINGS, profile, pick.provider, pick.model, sid || '', liveModel]
  const query = useQuery({
    queryKey,
    queryFn: () => {
      const qs = new URLSearchParams({
        provider: pick.provider, model: pick.model, session: sid || '', live_model: liveModel
      })
      return rest('/model-settings?' + qs.toString())
    }
  })
  const data = query.data
  const models = useQuery({
    queryKey: [...MODEL_SETTINGS, 'models', profile, data?.provider || ''],
    enabled: !!data?.provider,
    queryFn: () => rest(`/model-settings/models?provider=${encodeURIComponent(data.provider)}`)
  })
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState({ provider: '', model: '' })

  // Load the form from what is saved whenever the model or scope changes.
  useEffect(() => {
    if (!data) return
    const row = scope === 'model' ? data.saved : data.defaults
    setForm({
      ctxMode: data.context_override ? 'custom' : 'auto', ctx: data.context_override ? String(data.context_override) : '',
      outMode: row.max_output ? 'custom' : 'auto', out: row.max_output ? String(row.max_output) : '',
      sampling: Object.fromEntries(Object.entries(row.sampling || {}).map(([k, v]) => [k, String(v)])),
      routing: scope === 'model' ? row.nanogpt_provider || null : null
    })
    setDraft({ provider: data.provider, model: data.model })
  }, [data?.provider, data?.model, data?.now, scope])

  if (query.error) return jsx('p', { className: 'py-4 text-sm', children: `Could not load model settings (${query.error.message || query.error}). Restart Hermes if the plugin was just updated.` })
  if (!data || !form) return jsx('p', { className: `py-4 ${small}`, children: 'Loading…' })

  const d = data.detected || {}
  const nano = data.provider === 'nanogpt'
  const reset = async row => {
    setBusy(true)
    try {
      const next = await rest('/model-settings', { method: 'POST', body: {
        provider: row.provider, model: row.model, scope: 'model', values: {}, set_context: true, context_window: null,
        session: sid || '', live_model: liveModel, view_provider: data.provider, view_model: data.model
      } })
      client.setQueryData(queryKey, next)
      host.notify({ kind: 'info', message: `${row.model} is back to Auto and Default.` })
    } catch (error) {
      host.notifyError(error, 'The settings were not reset')
    } finally {
      setBusy(false)
    }
  }
  const save = async () => {
    setBusy(true)
    try {
      const values = {
        max_output: form.outMode === 'custom' && form.out ? Number(form.out) : null,
        sampling: Object.fromEntries(Object.entries(form.sampling).filter(([, v]) => v !== '' && v != null).map(([k, v]) => [k, Number(v)])),
        nanogpt_provider: scope === 'model' && nano ? form.routing : null
      }
      const body = { provider: data.provider, model: data.model, scope, values, session: sid || '', live_model: liveModel }
      if (scope === 'model') Object.assign(body, { set_context: true, context_window: form.ctxMode === 'custom' && form.ctx ? Number(form.ctx) : null })
      const next = await rest('/model-settings', { method: 'POST', body })
      client.setQueryData(queryKey, next)
      client.invalidateQueries({ queryKey: MODEL_OPTIONS })
      host.notify({ kind: 'info', message: next.message })
    } catch (error) {
      host.notifyError(error, 'Model settings were not saved')
    } finally {
      setBusy(false)
    }
  }
  const isCurrent = data.current?.model && data.current.model === data.model && data.current.provider === data.provider
  const listId = 'accounts-model-ids'

  return jsxs('div', {
    className: 'flex flex-col gap-4 py-2',
    children: [
      jsxs('div', {
        className: 'flex flex-col gap-1 rounded-lg bg-(--ui-stroke-tertiary)/30 p-3 text-sm',
        children: [
          jsx('span', { className: 'font-medium', children: 'How it works' }),
          jsx('span', { className: 'text-(--ui-text-secondary)', children: 'Auto is the recommended choice: the context window and output length follow the model (NanoGPT reports its real limits for every model). Change a value only when you need to; Advanced settings stay Default unless you set them. Settings apply to new messages at once.' })
        ]
      }),
      jsxs(Card, {
        title: 'Model',
        right: isCurrent ? 'the current chat\'s model' : data.current?.model ? '' : 'Hermes\'s default model',
        children: [
          jsxs('div', {
            className: 'flex flex-wrap items-center gap-2',
            children: [
              jsx(Input, { value: draft.provider, placeholder: 'provider', className: 'h-8 w-32', onChange: e => setDraft({ ...draft, provider: e.target.value }) }),
              jsx(Input, { value: draft.model, placeholder: 'model id', list: listId, className: 'h-8 min-w-64 flex-1', onChange: e => setDraft({ ...draft, model: e.target.value }), onKeyDown: e => { if (e.key === 'Enter') setPick({ ...draft }) } }),
              jsx('datalist', { id: listId, children: (models.data?.models || []).slice(0, 1500).map(m => jsx('option', { value: m.id, children: m.name !== m.id ? m.name : undefined }, m.id)) }),
              jsx(Button, { size: 'sm', variant: 'outline', disabled: !draft.model.trim(), onClick: () => setPick({ ...draft }), children: 'Open' }),
              data.current?.model && !isCurrent && jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => setPick({ provider: '', model: '' }), children: 'Current chat\'s model' })
            ]
          }),
          jsx('span', { className: small, children: modelLine(data) || (nano && !data.nanogpt?.catalog_known ? 'NanoGPT\'s model list is still loading: reopen in a moment.' : 'No details known for this model.') })
        ]
      }),
      jsx(Choice, {
        value: scope, onChange: setScope,
        options: [['model', `This model${data.model ? `: ${data.model}` : ''}`, 'Settings for this model on this provider'], ['default', 'All models', 'Used by every model that has no setting of its own']]
      }),
      jsxs(Card, {
        title: 'Context and output',
        children: [
          scope === 'model' && jsx(TokenSetting, {
            label: 'Context window', mode: form.ctxMode, value: form.ctx, disabled: busy || !data.model,
            setMode: m => setForm({ ...form, ctxMode: m }), setValue: v => setForm({ ...form, ctx: v }),
            autoText: d.context ? `${num(d.context)} tokens (${d.context_source})` : 'Hermes decides',
            note: form.ctxMode === 'custom' ? 'Saved in Hermes\'s own model settings (model_overrides), so compaction uses it too. Set it lower to compact earlier and spend less per message.' : ''
          }),
          jsx(TokenSetting, {
            label: 'Max output', mode: form.outMode, value: form.out, disabled: busy,
            setMode: m => setForm({ ...form, outMode: m }), setValue: v => setForm({ ...form, out: v }),
            autoText: scope === 'default' ? 'each model\'s own Auto' : d.auto_max_output ? `${num(d.auto_max_output)} tokens (recommended)` : 'the provider\'s default',
            note: d.model_max_output ? `This model accepts up to ${num(d.model_max_output)}; a larger number is lowered to that. Thinking counts toward the output.` : (scope === 'default' ? 'Lowered to each model\'s own limit where it is known.' : '')
          })
        ]
      }),
      nano && scope === 'model' && data.model && jsx(ProviderPicker, { data, routing: form.routing, setRouting: r => setForm({ ...form, routing: r }), disabled: busy }),
      jsx(Advanced, { fields: data.fields, sampling: form.sampling, setSampling: s => setForm({ ...form, sampling: s }), disabled: busy, scope }),
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-2',
        children: [
          jsx(Button, { size: 'sm', disabled: busy || (scope === 'model' && !data.model), onClick: save, children: busy ? 'Saving…' : 'Save' }),
          jsx(Button, {
            size: 'sm', variant: 'outline', disabled: busy,
            onClick: () => setForm({ ctxMode: 'auto', ctx: '', outMode: 'auto', out: '', sampling: {}, routing: null }),
            children: 'Back to Auto and Default'
          }),
          nano && jsx(Button, {
            size: 'sm', variant: 'ghost', disabled: busy,
            title: 'Re-reads NanoGPT\'s public model list: context windows, output limits, reasoning levels',
            onClick: async () => { try { host.notify({ kind: 'info', message: (await rest('/nanogpt/catalog/refresh', { method: 'POST', body: {} })).message }); query.refetch() } catch (e) { host.notifyError(e, 'Could not refresh') } },
            children: 'Refresh NanoGPT model list'
          })
        ]
      }),
      jsx(Customised, { rows: data.customised, shown: data, disabled: busy, onReset: reset, onOpen: row => { setScope('model'); setPick({ provider: row.provider, model: row.model }) } })
    ]
  })
}

export default {
  id: ID,
  name: 'Accounts',
  register(ctx) {
    rest = ctx.rest
    ctx.register({ id: 'menu', area: 'statusBar.right', order: 104, render: () => jsx(KeyMenu, {}) })
    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Accounts',
      icon: 'key',
      render: () => jsx(SettingsPage, {}),
      children: [
        { id: 'models', title: 'Model settings', render: () => jsx(ModelSettingsPage, {}) }
      ]
    })
  }
}
