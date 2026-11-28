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
  const busy = useValue(host.state.busy)
  const client = useQueryClient()
  const [other, setOther] = useState('')
  const queryKey = [ID, 'state', sid || '']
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
            current ? `${title(current)} · ${current.using || 'all keys limited'}` : 'keys',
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
                    children: `${p.using || 'all limited'} · ${p.keys.length} key${p.keys.length === 1 ? '' : 's'}`
                  })
                ]
              }, p.name)
            )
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
function useAction() {
  const client = useQueryClient()
  const [pending, setPending] = useState('')
  const run = async (tag, path, body, { quiet = false } = {}) => {
    setPending(tag)
    try {
      const next = await rest(path, { method: 'POST', body })
      if (next.providers) client.setQueryData(SETTINGS_KEY, old => ({ ...old, ...next }))
      client.invalidateQueries({ queryKey: [ID, 'state'] })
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
              ? `${count} key${count === 1 ? '' : 's'} · using ${provider.using || 'none (all limited)'}${provider.auto ? ' · auto-switch on' : ''}`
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
  const query = useQuery({ queryKey: SETTINGS_KEY, queryFn: () => rest('/settings') })
  const action = useAction()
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
      render: () => jsx(SettingsPage, {})
    })
  }
}
