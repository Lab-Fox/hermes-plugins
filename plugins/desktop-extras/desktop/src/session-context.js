// Session Context: a context meter that mirrors Hermes's own, with a fuller popover, and a Context tab.
//
// build.py wraps this file in a function so its names cannot clash with Word Suggest's (both had an `ID`,
// for one). It is therefore a function BODY, not a module: no imports (build.py writes them at the top of
// plugin.js) and it ends in `return`. main.js calls start(scope) when the feature's switch is on; everything
// registered through `scope` is removed when the switch goes off.

const TAB_ID = 'desktop-extras.context'
let rest = null // scope.rest, set in start(): the door to dashboard/plugin_api.py
// Settings → Plugins → Accounts → Model settings (pluginSettingsHref('accounts', 'models')).
const MODEL_SETTINGS_HREF = '/settings?tab=plugins&plugin=accounts&ppage=models'
let closeTab = null // closes the Context tab if it is open; the feature closes it when switched off

// ── formatting ───────────────────────────────────────────────────────────────
const num = n => Number(n || 0).toLocaleString('en-US')
const compact = n => {
  const v = Number(n || 0)
  if (v >= 1e6) return `${(v / 1e6).toFixed(v >= 1e7 ? 0 : 1)}M`
  if (v >= 1e3) return `${Math.round(v / 1e3)}k`
  return String(v)
}
const money = usd => {
  const v = Number(usd || 0)
  return `$${v > 0 && v < 0.01 ? v.toFixed(4) : v.toFixed(2)}`
}
const when = seconds =>
  seconds
    ? new Date(seconds * 1000).toLocaleString(undefined, {
        month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit'
      })
    : '—'

function openContext() {
  if (typeof host.openWorkspace !== 'function') {
    host.notify({ kind: 'info', message: 'This Hermes Desktop version cannot open plugin tabs. Update Hermes Desktop.' })
    return
  }
  // openWorkspace is a host door, not a ctx registration, so nothing removes the tab for us when the
  // feature is switched off; keep its closer. Re-opening the same id fronts the tab and returns a new one.
  closeTab = host.openWorkspace(TAB_ID, {
    title: 'Context',
    minWidth: 420,
    render: () => jsx(ContextView, {}),
    onClose: () => { closeTab = null }
  })
}

// ── the context meter ────────────────────────────────────────────────────────
// It mirrors Hermes's own status-bar meter (apps/desktop/src/app/shell/hooks/use-statusbar-items.tsx,
// `context-usage`): the same `12k/128k` label, the same `[███░░░░░░░] 23%` bar, the same popover chrome (a
// `variant: 'menu'` status-bar item with `menuContent`), and the same first section (the context-window
// breakdown by category from `session.context_breakdown`, compressions, Compact conversation). Below that it
// adds what Hermes's panel does not show. Hermes's meter has no slot a plugin can add to, so this replaces it
// rather than extends it: hide Hermes's own meter (right-click the status bar) and keep this one.

const BAR_WIDTH = 10

function contextBar(percent) {
  const bounded = Math.max(0, Math.min(100, Number(percent || 0)))
  const filled = Math.round((bounded / 100) * BAR_WIDTH)
  return `${'█'.repeat(filled)}${'░'.repeat(BAR_WIDTH - filled)}`
}

function meterLabel(usage) {
  if (usage?.context_max) {
    return `${usage.context_estimated ? '~' : ''}${compact(usage.context_used ?? 0)}/${compact(usage.context_max)}`
  }
  return usage?.total > 0 ? `${compact(usage.total)} tok` : '—'
}

function meterBar(usage) {
  if (!usage?.context_max) return ''
  const pct = Math.max(0, Math.min(100, Math.round(usage.context_percent ?? 0)))
  return `[${contextBar(usage.context_percent)}] ${usage.context_estimated ? '~' : ''}${pct}%`
}

// Label and detail are live components, so the status-bar item is registered once and never re-registered
// (re-registering on every usage change would churn the registry and the feature scope).
function MeterLabel() {
  return meterLabel(useValue(host.state.focusedUsage))
}

function MeterDetail() {
  const usage = useValue(host.state.focusedUsage)
  const bar = meterBar(usage)
  if (!bar) return null
  if (!usage?.compressions) return bar
  return jsxs('span', { className: 'inline-flex items-center gap-1.5', children: [bar, `⧉ ${usage.compressions}`] })
}

const panelText = 'text-[0.6875rem]'
const muted = 'text-(--ui-text-tertiary)'

function Row({ label, value, hint }) {
  return jsxs('div', {
    className: 'flex items-center justify-between gap-3',
    title: hint,
    children: [
      jsx('span', { className: `truncate ${muted}`, children: label }),
      jsx('span', { className: 'shrink-0 tabular-nums', children: value })
    ]
  })
}

function Heading({ children }) {
  return jsx('p', { className: `mt-1 border-t border-(--ui-stroke-tertiary) pt-2 ${panelText} font-medium`, children })
}

const note = text => jsx('p', { className: `${panelText} ${muted}`, children: text })

function Breakdown({ categories, segmentTotal }) {
  return jsxs('div', {
    className: 'flex flex-col gap-2.5',
    children: [
      jsx('div', {
        className: 'flex h-1.5 overflow-hidden rounded-full bg-(--ui-stroke-tertiary)',
        children: categories.map(c => jsx('span', {
          className: 'h-full min-w-px',
          style: { background: c.color, width: `${(c.tokens / segmentTotal) * 100}%` }
        }, c.id))
      }),
      jsx('ul', {
        className: 'flex flex-col gap-1',
        children: categories.map(c => jsxs('li', {
          className: 'flex items-center justify-between gap-2',
          children: [
            jsxs('span', {
              className: 'flex min-w-0 items-center gap-2',
              children: [
                jsx('span', { className: 'size-2 shrink-0 rounded-[2px]', style: { background: c.color } }),
                jsx('span', { className: `truncate ${muted}`, children: c.label })
              ]
            }),
            jsx('span', { className: 'shrink-0 tabular-nums', children: `~${compact(c.tokens)}` })
          ]
        }, c.id))
      })
    ]
  })
}

function ChatSoFar({ d, usage }) {
  const t = d.tokens
  const models = d.models.length > 1 ? d.models.slice(0, 4) : []
  return jsxs('div', {
    className: `flex flex-col gap-1 ${panelText}`,
    children: [
      jsx(Row, { label: 'Model', value: d.session.model || '—', hint: d.session.provider }),
      jsx(Row, { label: 'Total tokens', value: num(t.total), hint: 'Input + output + cache read + cache write' }),
      jsx(Row, { label: 'Input · output', value: `${compact(t.input)} · ${compact(t.output)}` }),
      t.reasoning > 0 && jsx(Row, { label: 'Reasoning', value: compact(t.reasoning) }),
      jsx(Row, {
        label: 'Cache read · write',
        value: `${compact(t.cache_read)} · ${compact(t.cache_write)}` +
          (usage.cache_hit_pct != null ? ` (${usage.cache_hit_pct}% hit)` : '')
      }),
      jsx(Row, {
        label: 'Cost',
        value: `${money(d.cost.usd)}${d.cost.billed ? '' : d.cost.usd ? ' est.' : ''}`,
        hint: d.cost.billed ? 'Reported by the provider' : 'Estimated from the listed price'
      }),
      jsx(Row, {
        label: 'API calls',
        value: num(d.api_calls) + (usage.avg_tps ? ` · ${Math.round(usage.avg_tps)} tok/s` : '')
      }),
      jsx(Row, {
        label: 'Messages',
        value: `${num(d.counts.user || 0)} you · ${num(d.counts.assistant || 0)} AI · ${num(d.counts.tool || 0)} tool`
      }),
      d.session.segments > 1 &&
        jsx(Row, { label: 'Compressed', value: `${d.session.segments - 1}× (totals cover all of it)` }),
      models.length > 0 && jsx(Heading, { children: 'By model' }),
      ...models.map((m, i) => jsx(Row, {
        label: `${m.model}${m.task ? ` (${m.task})` : ''}`,
        value: `${compact(m.tokens.input + m.tokens.output + m.tokens.cache_read + m.tokens.cache_write)} · ${money(m.cost_usd)}`
      }, `m${i}`))
    ]
  })
}

function MeterPanel({ close }) {
  const usage = useValue(host.state.focusedUsage) || {}
  const runtimeId = useValue(host.state.focusedSessionId)
  const storedId = useValue(host.state.focusedStoredSessionId)
  const profile = useValue(host.state.profile) || ''
  const busy = useValue(host.state.busy)
  const [confirming, setConfirming] = useState(false)

  // Hermes's own breakdown, fetched the way its meter does (not mid-turn: the gateway has no figure then).
  const breakdown = useQuery({
    queryKey: ['desktop-extras', 'breakdown', profile, runtimeId],
    queryFn: () => host.request('session.context_breakdown', { session_id: runtimeId }),
    enabled: !!runtimeId && !busy,
    staleTime: 15000
  })
  // The extras come from this plugin's backend: the whole chat, including the parts before a compression.
  const summary = useQuery({
    queryKey: [TAB_ID, 'session', profile, storedId],
    queryFn: () => rest(`/session?id=${encodeURIComponent(storedId)}`),
    enabled: !!storedId,
    staleTime: 15000
  })

  const prompt = usePrompt(storedId, profile)

  const b = breakdown.data || {}
  const max = usage.context_max || b.context_max || 0
  const used = usage.context_used ?? b.context_used ?? 0
  const estimated = usage.context_estimated ?? b.context_estimated
  const percent = Math.max(0, Math.min(100, Math.round(usage.context_percent ?? b.context_percent ?? 0)))
  const categories = Array.isArray(b.categories) ? b.categories : []
  const segmentTotal = categories.reduce((sum, c) => sum + (c.tokens || 0), 0) || used || 1

  const compactNow = () => {
    setConfirming(false)
    close?.()
    // The same `/compress` command Hermes's own Compact button runs, sent to this chat.
    if (!runtimeId || !host.composer.submit(runtimeId, '/compress')) {
      host.notify({ kind: 'info', message: 'Open the chat first, then compact it.' })
    }
  }

  const openDetails = () => {
    close?.()
    openContext()
  }

  const compactRow = !runtimeId ? null : confirming
    ? jsxs('div', {
        className: `flex items-center justify-between gap-2 ${panelText}`,
        children: [
          jsx('span', { children: 'Summarise older turns to free space?' }),
          jsxs('span', {
            className: 'flex gap-1',
            children: [
              jsx(Button, { size: 'xs', variant: 'ghost', onClick: () => setConfirming(false), children: 'Cancel' }),
              jsx(Button, { size: 'xs', onClick: compactNow, children: 'Compact' })
            ]
          })
        ]
      })
    : jsx(Button, {
        size: 'xs', variant: 'ghost', className: 'w-full justify-start', disabled: busy,
        onClick: () => setConfirming(true), children: 'Compact conversation'
      })

  let details
  if (!storedId) details = note('Appears after the first message.')
  else if (summary.error) details = note(`Details unavailable (${summary.error.message || summary.error}).`)
  else if (!summary.data) details = note('Loading…')
  else details = jsx(ChatSoFar, { d: summary.data, usage })

  return jsxs('div', {
    className: 'flex w-80 flex-col gap-2.5 p-3 text-[0.75rem]',
    children: [
      // ── what Hermes's meter shows ──
      jsxs('div', {
        className: 'flex items-baseline justify-between gap-2',
        children: [
          jsx('p', { className: 'font-medium', children: 'Context window' }),
          jsx('span', {
            className: `${panelText} ${muted}`,
            children: max ? `${estimated ? '~' : ''}${compact(used)} / ${compact(max)} tokens` : 'no reading yet'
          })
        ]
      }),
      jsxs('p', {
        className: `flex items-center justify-between gap-2 ${panelText}`,
        children: [
          jsx('span', { children: `${estimated ? '~' : ''}${percent}% full` }),
          usage.compressions !== undefined && jsx('span', { className: muted, children: `compressed ${usage.compressions}×` })
        ]
      }),
      categories.length
        ? jsx(Breakdown, { categories, segmentTotal })
        : note(busy ? 'Updates when the reply finishes.' : breakdown.isLoading ? 'Loading…' : 'No breakdown for this chat yet.'),
      compactRow,
      // Context window, max output and the rest live in Accounts → Model settings (that plugin owns the
      // providers and the request hook); this is the shortcut to them for the chat's model.
      jsx(Button, {
        size: 'xs', variant: 'ghost', className: 'w-full justify-start',
        title: 'Accounts plugin: context window, max output, NanoGPT provider and sampling settings for this model',
        onClick: () => { close?.(); host.navigate(MODEL_SETTINGS_HREF) },
        children: 'Context and output settings…'
      }),
      // ── what Hermes's meter does not show ──
      jsx(Heading, { children: 'This chat so far' }),
      details,
      prompt.data?.rule.off_now.length > 0 && jsxs('div', {
        className: `${panelText} rounded border border-(--ui-accent)/40 px-2 py-1`,
        children: [promptStatus(prompt.data), max ? jsx('span', { className: muted, children: ' The numbers above still count the whole prompt until a reply comes back.' }) : null]
      }),
      jsx(Button, {
        size: 'xs', variant: 'outline', className: 'mt-1 w-full',
        onClick: openDetails, children: 'Open full details (choose the prompt, every message)'
      })
    ]
  })
}

// ── Prompt control: what is sent to the AI ───────────────────────────────────
// The choice is saved by the backend (/prompt) and applied to every request by prompt_control.py.

const PROMPT = [TAB_ID, 'prompt']
const usePrompt = (sid, profile = '') => useQuery({
  queryKey: [...PROMPT, profile, sid || ''],
  queryFn: () => {
    const qs = new URLSearchParams({ session: sid || '' })
    return rest('/prompt?' + qs.toString())
  },
  staleTime: 5000
})

/** One line that says what the AI gets, for the tab and the meter's popover. */
function promptStatus(state) {
  const off = state.rule.off_now.length
  if (!off) return 'Everything is sent: Hermes works as an agent.'
  if (state.rule.send === 'none') return 'Plain chatbot: only your messages and the AI\'s replies are sent.'
  return `${off} of ${state.parts.length} parts are not sent.${state.rule.off_now.includes('tools') ? ' Tools are off, so the AI can only talk.' : ''}`
}

/** A checkbox that can also show "some of them". */
function Tick({ checked, some, disabled, onChange, label, id }) {
  return jsx('input', {
    type: 'checkbox', id, checked, disabled, 'aria-label': label,
    className: 'mt-0.5 size-4 shrink-0 cursor-pointer', style: { accentColor: 'var(--ui-accent)' },
    ref: node => { if (node) node.indeterminate = !!some },
    onChange: event => onChange(event.target.checked)
  })
}

function PartRow({ part, sent, tokens, known, disabled, onChange }) {
  const [open, setOpen] = useState(false)
  const id = `desktop-extras-part-${part.id}`
  const present = part.group === 'extra' || !known || !!part.text
  return jsxs('div', {
    className: 'border-b border-(--ui-stroke-secondary) px-3 py-2 last:border-b-0',
    children: [
      jsxs('div', {
        className: 'flex items-start gap-2.5',
        children: [
          jsx(Tick, { id, checked: sent, disabled, onChange, label: `Send: ${part.label}` }),
          jsxs('label', {
            htmlFor: id, className: `min-w-0 flex-1 cursor-pointer ${present ? '' : 'opacity-60'}`,
            children: [
              jsx('div', { className: `text-sm ${sent ? '' : 'line-through opacity-70'}`, children: part.label }),
              jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: part.about })
            ]
          }),
          jsx('span', {
            className: 'shrink-0 text-xs tabular-nums text-(--ui-text-tertiary)',
            children: tokens ? `~${compact(tokens)} tokens` : known && !present ? 'not in this chat' : ''
          }),
          part.text && jsx('button', {
            type: 'button', className: 'shrink-0 text-xs text-(--ui-accent)', 'aria-expanded': open,
            onClick: () => setOpen(!open), children: open ? 'Hide' : 'Read'
          })
        ]
      }),
      open && jsx('div', { className: `${preClass} ${boxClass} mt-2 max-h-72 overflow-auto p-2`, children: part.text })
    ]
  })
}

const PROMPT_PRESETS = [
  { id: 'full', label: 'Full Agent', hint: 'Everything sent: tools, skills, memory, workspace.', body: () => ({ send: 'all', off: [] }) },
  {
    id: 'coding', label: 'Lean Coding', hint: 'Keeps persona, coding/project/workspace, tools, skills and plugins; strips memory/help/platform/notes.',
    body: every => ({ send: 'custom', off: ['help', 'platform', 'memory', 'user', 'memory_plugin', 'session', 'notes'].filter(id => every.includes(id)) })
  },
  {
    id: 'chat', label: 'Chat + Memory', hint: 'Fast conversational mode that still remembers you (no tools, skills, or coding boilerplate).',
    body: every => ({ send: 'custom', off: every.filter(id => !['identity', 'memory', 'user', 'memory_plugin', 'other'].includes(id)) })
  },
  { id: 'plain', label: 'Plain Chatbot', hint: 'Nothing sent: only your messages and the AI\'s replies.', body: () => ({ send: 'none', off: [] }) }
]

function PromptControl({ sid, profile = '' }) {
  const client = useQueryClient()
  const query = usePrompt(sid, profile)
  const runtimeId = useValue(host.state.focusedSessionId)
  const [scope, setScope] = useState(null) // null: this chat when it has a choice of its own, else all chats
  const [advanced, setAdvanced] = useState(null) // null: open when a custom choice is in use
  const [saving, setSaving] = useState(false)
  // Hermes's own count of the tool definitions; the stored prompt does not contain them.
  const breakdown = useQuery({
    queryKey: ['desktop-extras', 'breakdown', profile, runtimeId],
    queryFn: () => host.request('session.context_breakdown', { session_id: runtimeId }),
    enabled: !!runtimeId, staleTime: 15000
  })
  if (query.error) return jsx('div', { className: `${boxClass} p-3 text-sm text-(--ui-text-tertiary)`, children: `Prompt control could not load (${query.error.message || query.error}). Restart Hermes if the plugin was just updated.` })
  const state = query.data
  if (!state) return jsx('div', { className: `${boxClass} p-3 text-sm text-(--ui-text-tertiary)`, children: 'Loading…' })

  const forChat = !!sid && (scope ? scope === 'chat' : state.own)
  const rule = forChat && !state.own ? state.all : forChat ? state.rule : state.all
  const every = state.parts.map(part => part.id)
  const off = new Set(rule.send === 'none' ? every : rule.send === 'all' ? [] : rule.off)
  const toolTokens = (breakdown.data?.categories || []).filter(c => /tool|mcp/i.test(c.id || '')).reduce((sum, c) => sum + (c.tokens || 0), 0)
  const tokensOf = part => part.id === 'tools' ? toolTokens : part.tokens
  const total = state.parts.reduce((sum, part) => sum + tokensOf(part), 0)
  const sentTokens = state.parts.reduce((sum, part) => sum + (off.has(part.id) ? 0 : tokensOf(part)), 0)
  const showAdvanced = advanced ?? rule.send === 'custom'

  const save = async body => {
    setSaving(true)
    try {
      client.setQueryData([...PROMPT, profile, sid || ''], await rest('/prompt', { method: 'POST', body: { session: sid || '', scope: forChat ? 'chat' : 'all', ...body } }))
      client.invalidateQueries({ queryKey: PROMPT })
    } catch (error) {
      host.notifyError(error, 'The choice was not saved')
    } finally {
      setSaving(false)
    }
  }
  const setParts = next => save(next.size === 0 ? { send: 'all', off: rule.off } : next.size === every.length ? { send: 'none', off: rule.off } : { send: 'custom', off: [...next] })
  const toggle = (id, on) => { const next = new Set(off); if (on) next.delete(id); else next.add(id); return setParts(next) }
  const group = name => state.parts.filter(part => part.group === name)
  const list = name => jsx('div', {
    className: boxClass,
    children: group(name).map(part => jsx(PartRow, {
      part, sent: !off.has(part.id), tokens: tokensOf(part), known: state.known, disabled: saving, onChange: on => toggle(part.id, on)
    }, part.id))
  })
  const small = 'text-xs text-(--ui-text-tertiary)'

  return jsxs('div', {
    className: 'flex flex-col gap-3',
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-2',
        children: [
          jsx('span', { className: small, children: 'Choose for' }),
          jsx(Button, { size: 'xs', variant: forChat ? 'outline' : 'default', onClick: () => setScope('all'), children: 'All chats' }),
          jsx(Button, { size: 'xs', variant: forChat ? 'default' : 'outline', disabled: !sid, title: sid ? '' : 'Send a first message to choose for one chat', onClick: () => setScope('chat'), children: 'This chat only' }),
          state.own && jsx(Button, {
            size: 'xs', variant: 'ghost', disabled: saving, title: 'Forget this chat\'s own choice',
            onClick: async () => { await save({ scope: 'chat', reset: true }); setScope('all') }, children: 'Use "All chats" here again'
          })
        ]
      }),
      jsxs('div', {
        className: `${boxClass} flex items-start gap-2.5 p-3`,
        children: [
          jsx(Tick, {
            id: 'desktop-extras-send-all', checked: off.size === 0, some: off.size > 0 && off.size < every.length, disabled: saving,
            label: 'Send the whole prompt', onChange: on => save({ send: on ? 'all' : 'none', off: rule.off })
          }),
          jsxs('label', {
            htmlFor: 'desktop-extras-send-all', className: 'min-w-0 flex-1 cursor-pointer',
            children: [
              jsx('div', { className: 'text-sm font-medium', children: 'Send the whole prompt' }),
              jsx('div', { className: small, children: 'Ticked: Hermes is an agent with tools, skills and memory. Not ticked: a plain chatbot that gets only the conversation.' })
            ]
          }),
          total > 0 && jsx('span', { className: `shrink-0 tabular-nums ${small}`, children: `~${compact(sentTokens)} of ~${compact(total)} tokens` })
        ]
      }),
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-1.5',
        children: [
          jsx('span', { className: small, children: 'Presets:' }),
          ...PROMPT_PRESETS.map(p => jsx(Button, {
            size: 'xs', variant: 'outline', disabled: saving, title: p.hint,
            onClick: () => save(p.body(every)),
            children: p.label
          }, p.id))
        ]
      }),
      jsxs('div', {
        className: 'flex flex-wrap items-center gap-2',
        children: [
          jsx('button', {
            type: 'button', className: 'text-sm', 'aria-expanded': showAdvanced, onClick: () => setAdvanced(!showAdvanced),
            children: `${showAdvanced ? '▾' : '▸'} Advanced: choose the parts`
          }),
          jsx('span', { className: `ml-auto ${small}`, children: off.size ? `${every.length - off.size} of ${every.length} sent` : 'all sent' }),
          rule.send !== 'custom' && rule.off.length > 0 &&
            jsx(Button, { size: 'xs', variant: 'ghost', disabled: saving, onClick: () => save({ send: 'custom', off: rule.off }), children: 'Use my last selection' })
        ]
      }),
      showAdvanced && jsxs('div', {
        className: 'flex flex-col gap-2',
        children: [
          jsx('div', { className: small, children: 'System prompt' }), list('prompt'),
          jsx('div', { className: small, children: 'Sent beside it' }), list('extra')
        ]
      }),
      jsx('div', {
        className: small,
        children: (forChat || !state.own ? '' : 'This chat has its own choice, so it does not follow this one. ') +
          'A change counts from your next message and is not saved into the chat, so you can switch back at any time. ' +
          'Scheduled jobs and subagents always get everything. The first reply after a change costs a little more, because the provider\'s cache starts over.'
      })
    ]
  })
}

// ── Context tab ──────────────────────────────────────────────────────────────
function Field({ label, value, hint }) {
  return jsxs('div', {
    className: 'min-w-0',
    title: hint,
    children: [
      jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: label }),
      jsx('div', { className: 'mt-1 truncate text-sm font-medium tabular-nums', children: value })
    ]
  })
}

function Section({ title, right, children }) {
  return jsxs('div', {
    className: 'mt-8',
    children: [
      jsxs('div', {
        className: 'mb-2 flex items-center justify-between',
        children: [jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: title }), right]
      }),
      children
    ]
  })
}

const boxClass = 'rounded-md border border-(--ui-stroke-secondary)'
const preClass = 'whitespace-pre-wrap break-words font-mono text-xs leading-relaxed'

function SystemPrompt({ text }) {
  const [open, setOpen] = useState(false)
  if (!text) return jsx('div', { className: `${boxClass} p-3 text-sm text-(--ui-text-tertiary)`, children: 'Not stored for this session.' })
  return jsxs('div', {
    className: `${boxClass} p-3`,
    children: [
      jsx('div', { className: `${preClass} ${open ? '' : 'max-h-24 overflow-hidden'}`, children: text }),
      text.length > 400 &&
        jsx('button', {
          type: 'button',
          className: 'mt-2 text-xs text-(--ui-accent)',
          onClick: () => setOpen(!open),
          children: open ? 'Show less' : `Show all (${num(text.length)} characters)`
        })
    ]
  })
}

function MessageRow({ sessionId, message }) {
  const [open, setOpen] = useState(false)
  const detail = useQuery({
    queryKey: [TAB_ID, 'message', sessionId, message.id],
    queryFn: () => rest(`/message?session=${encodeURIComponent(sessionId)}&id=${message.id}`),
    enabled: open,
    staleTime: Infinity
  })
  const body = detail.data
  const text = body ? [body.reasoning && `[reasoning]\n${body.reasoning}`, body.content,
    body.tool_calls && `[tool calls]\n${typeof body.tool_calls === 'string' ? body.tool_calls : JSON.stringify(body.tool_calls, null, 2)}`]
    .filter(Boolean).join('\n\n') : ''
  return jsxs('div', {
    className: 'border-b border-(--ui-stroke-secondary) last:border-b-0',
    children: [
      jsxs('button', {
        type: 'button',
        className: 'flex w-full items-center gap-2 px-3 py-2 text-left text-xs hover:opacity-80',
        onClick: () => setOpen(!open),
        children: [
          jsx('span', { className: 'font-medium', children: message.role }),
          jsx('span', {
            className: 'min-w-0 flex-1 truncate text-(--ui-text-tertiary)',
            children: `• #${message.id}${message.tool_name ? ` • ${message.tool_name}` : ''} • ${num(message.chars)} chars`
          }),
          jsx('span', { className: 'shrink-0 text-(--ui-text-tertiary)', children: when(message.timestamp) }),
          jsx('span', { className: 'shrink-0 text-(--ui-text-tertiary)', children: open ? '▾' : '▸' })
        ]
      }),
      open &&
        jsx('div', {
          className: 'px-3 pb-3',
          children: detail.isLoading
            ? jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: 'Loading…' })
            : detail.error
              ? jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: `Could not load: ${detail.error.message || detail.error}` })
              : jsxs('div', {
                  children: [
                    jsx('div', { className: `${preClass} max-h-96 overflow-auto`, children: text || '(empty)' }),
                    text && jsx('div', { className: 'mt-2', children: jsx(CopyButton, { text }) })
                  ]
                })
        })
    ]
  })
}

function ContextView() {
  const sid = useValue(host.state.focusedStoredSessionId)
  const profile = useValue(host.state.profile) || ''
  return jsx(ScrollArea, {
    className: 'h-full',
    children: jsxs('div', {
      // A direct style: Hermes's stylesheet only has the classes Hermes itself uses, and this width is not one.
      className: 'mx-auto p-6', style: { maxWidth: '64rem' },
      children: [
        jsx('div', { className: 'mb-3 text-sm font-medium', children: 'What is sent to the AI' }),
        jsx(PromptControl, { sid, profile }, `${profile}:${sid || 'new'}`),
        jsx('div', { className: 'mt-8 mb-3 text-sm font-medium', children: 'This chat' }),
        jsx(ChatDetails, {})
      ]
    })
  })
}

function ChatDetails() {
  const sid = useValue(host.state.focusedStoredSessionId)
  const profile = useValue(host.state.profile) || ''
  const usage = useValue(host.state.focusedUsage)
  const busy = useValue(host.state.busy)
  const [roleFilter, setRoleFilter] = useState('all')
  const [msgQuery, setMsgQuery] = useState('')
  const query = useQuery({
    queryKey: [TAB_ID, 'session', profile, sid],
    queryFn: () => rest(`/session?id=${encodeURIComponent(sid)}`),
    enabled: !!sid,
    refetchInterval: 20000
  })
  // A finished turn changes every number here: refresh as soon as it ends.
  useEffect(() => {
    if (!busy && sid) query.refetch()
  }, [busy, sid])

  const note = text => jsx('div', { className: 'text-sm text-(--ui-text-tertiary)', children: text })
  if (!sid) return note('Open a chat to see its details. A brand-new chat appears here after its first message.')
  if (query.isLoading) return note('Loading…')
  if (query.error)
    return note(
      `Could not load this session (${query.error.message || query.error}). ` +
        'If you just installed the plugin, enable "desktop-extras" for this profile and restart Hermes.'
    )

  const d = query.data
  const t = d.tokens
  const limit = usage?.context_max
  const fields = [
    ['Session', d.session.title || 'Untitled', d.session.id],
    ['Messages', num(d.counts.total)],
    ['Provider', d.session.provider || '—'],
    ['Model', d.session.model || '—'],
    ['Context Limit', limit ? num(limit) : '—', 'The model\'s context window, reported while the chat is live'],
    ['Total Tokens', num(t.total), 'Input + output + cache read + cache write, over the whole chat'],
    ['Usage', usage?.context_percent != null ? `${usage.context_percent}%${usage.context_used ? ` (${num(usage.context_used)})` : ''}` : '—',
      'How full the context window is right now'],
    ['Input Tokens', num(t.input), 'Prompt tokens that were not served from cache'],
    ['Output Tokens', num(t.output)],
    ['Reasoning Tokens', num(t.reasoning)],
    ['Cache Tokens (read/write)', `${num(t.cache_read)} / ${num(t.cache_write)}`],
    ['User Messages', num(d.counts.user)],
    ['Assistant Messages', num(d.counts.assistant)],
    ['Total Cost', `${money(d.cost.usd)}${d.cost.billed ? '' : d.cost.usd ? ' (estimate)' : ''}`,
      d.cost.billed ? 'Reported by the provider' : 'Hermes\'s estimate from the model\'s listed price'],
    ['API Calls', num(d.api_calls)],
    ['Tool Results', num(d.counts.tool)],
    ['Session Created', when(d.session.created_at)],
    ['Last Activity', when(d.session.last_activity_at)]
  ]

  const needle = msgQuery.trim().toLowerCase()
  const filteredMessages = d.messages.filter(m => {
    if (roleFilter !== 'all' && m.role !== roleFilter) return false
    if (!needle) return true
    return String(m.tool_name || '').toLowerCase().includes(needle) ||
      String(m.role || '').toLowerCase().includes(needle) ||
      String(m.id || '').includes(needle)
  })
  const exportMd = [
    `# Session Summary: ${d.session.title || 'Untitled'}`,
    `- **Session ID:** \`${d.session.id}\``,
    `- **Provider / Model:** ${d.session.provider || '—'} / \`${d.session.model || '—'}\``,
    `- **Total Tokens:** ${num(t.total)} (in ${num(t.input)}, out ${num(t.output)}, cache read ${num(t.cache_read)}, cache write ${num(t.cache_write)})`,
    `- **Total Cost:** ${money(d.cost.usd)} (${d.cost.billed ? 'billed' : 'estimated'})`,
    `- **API Calls / Messages:** ${num(d.api_calls)} calls · ${num(d.counts.total)} messages (${num(d.counts.user)} user, ${num(d.counts.assistant)} assistant, ${num(d.counts.tool)} tool)`,
    d.models.length ? '\n## By Model\n' + d.models.map(m => `- \`${m.model}\` (${m.provider || '—'}): ${num(m.calls)} calls, ${compact(m.tokens.input + m.tokens.output + m.tokens.cache_read + m.tokens.cache_write)} tok, ${money(m.cost_usd)}`).join('\n') : ''
  ].filter(Boolean).join('\n')

  return jsxs('div', {
      children: [
        jsxs('div', {
          className: 'mb-4 flex items-center justify-end gap-2',
          children: [
            jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: 'Copy Markdown summary' }),
            jsx(CopyButton, { text: exportMd })
          ]
        }),
        jsx('div', {
          className: 'grid grid-cols-2 gap-x-8 gap-y-5',
          children: fields.map(([label, value, hint]) => jsx(Field, { label, value, hint }, label))
        }),
        d.session.segments > 1 &&
          jsx('div', {
            className: 'mt-4 text-xs text-(--ui-text-tertiary)',
            children: `This chat was compressed ${d.session.segments - 1} time(s); totals cover all of it.`
          }),
        d.models.length > 1 &&
          jsx(Section, {
            title: 'By model',
            children: jsx('div', {
              className: boxClass,
              children: d.models.map((m, i) =>
                jsxs('div', {
                  className: 'flex items-center gap-3 border-b border-(--ui-stroke-secondary) px-3 py-2 text-xs last:border-b-0',
                  children: [
                    jsx('span', { className: 'min-w-0 flex-1 truncate font-medium', children: `${m.model}${m.task ? ` (${m.task})` : ''}` }),
                    jsx('span', { className: 'text-(--ui-text-tertiary)', children: m.provider }),
                    jsx('span', { className: 'tabular-nums', children: `${num(m.calls)} calls` }),
                    jsx('span', {
                      className: 'tabular-nums',
                      children: `${compact(m.tokens.input + m.tokens.output + m.tokens.cache_read + m.tokens.cache_write)} tokens`
                    }),
                    jsx('span', { className: 'tabular-nums', children: money(m.cost_usd) })
                  ]
                }, i)
              )
            })
          }),
        jsx(Section, { title: 'System prompt as Hermes built it (the ticks above decide what is sent)', children: jsx(SystemPrompt, { text: d.system_prompt }) }),
        jsx(Section, {
          title: 'Raw messages',
          right: jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: `${num(filteredMessages.length)} of ${num(d.messages.length)} shown` }),
          children: jsxs('div', {
            className: 'flex flex-col gap-2',
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-center gap-1.5',
                children: [
                  ...[['all', 'All'], ['user', 'You'], ['assistant', 'AI'], ['tool', 'Tool']].map(([key, label]) => jsx(Button, {
                    size: 'xs', variant: roleFilter === key ? 'default' : 'outline',
                    onClick: () => setRoleFilter(key),
                    children: label
                  }, key)),
                  jsx('input', {
                    type: 'search',
                    value: msgQuery,
                    placeholder: 'Filter by tool name or #id…',
                    onChange: e => setMsgQuery(e.target.value),
                    className: 'ml-auto h-7 w-52 rounded border border-(--ui-stroke-secondary) bg-transparent px-2 text-xs'
                  })
                ]
              }),
              jsx('div', {
                className: boxClass,
                children: filteredMessages.length
                  ? filteredMessages.map(m => jsx(MessageRow, { sessionId: sid, message: m }, `${m.session_id}:${m.id}`))
                  : jsx('div', { className: 'p-3 text-sm text-(--ui-text-tertiary)', children: d.messages.length ? 'No messages match this filter.' : 'No messages stored yet.' })
              })
            ]
          })
        })
      ]
  })
}

function start(scope) {
  rest = scope.rest
  // Local ids are prefixed because both features share the plugin's id namespace.
  scope.registerMany([
    {
      id: 'context-meter',
      area: 'statusBar.right',
      order: 106,
      data: {
        id: 'desktop-extras.context-meter',
        label: jsx(MeterLabel, {}),
        detail: jsx(MeterDetail, {}),
        variant: 'menu',
        menuAlign: 'end',
        menuClassName: 'w-auto border-(--ui-stroke-secondary) p-0',
        menuContent: close => jsx(MeterPanel, { close }),
        toggleLabel: 'Context meter (Desktop Extras)'
      }
    },
    {
      id: 'context-open',
      area: 'palette',
      data: {
        id: 'desktop-extras.context.open',
        label: 'Open Session Context',
        keywords: ['context', 'tokens', 'cost', 'usage'],
        run: openContext
      }
    }
  ])
  scope.onDispose(() => closeTab?.())
}

return { start }
