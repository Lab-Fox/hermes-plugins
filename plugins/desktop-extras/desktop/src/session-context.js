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
  const busy = useValue(host.state.busy)
  const [confirming, setConfirming] = useState(false)

  // Hermes's own breakdown, fetched the way its meter does (not mid-turn: the gateway has no figure then).
  const breakdown = useQuery({
    queryKey: ['desktop-extras', 'breakdown', runtimeId],
    queryFn: () => host.request('session.context_breakdown', { session_id: runtimeId }),
    enabled: !!runtimeId && !busy,
    staleTime: 15000
  })
  // The extras come from this plugin's backend: the whole chat, including the parts before a compression.
  const summary = useQuery({
    queryKey: [TAB_ID, 'session', storedId],
    queryFn: () => rest(`/session?id=${encodeURIComponent(storedId)}`),
    enabled: !!storedId,
    staleTime: 15000
  })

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
      jsx(Button, {
        size: 'xs', variant: 'outline', className: 'mt-1 w-full', disabled: !storedId,
        onClick: openDetails, children: 'Open full details (system prompt, every message)'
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
  const usage = useValue(host.state.focusedUsage)
  const busy = useValue(host.state.busy)
  const query = useQuery({
    queryKey: [TAB_ID, 'session', sid],
    queryFn: () => rest(`/session?id=${encodeURIComponent(sid)}`),
    enabled: !!sid,
    refetchInterval: 20000
  })
  // A finished turn changes every number here: refresh as soon as it ends.
  useEffect(() => {
    if (!busy && sid) query.refetch()
  }, [busy, sid])

  const note = text => jsx('div', { className: 'p-6 text-sm text-(--ui-text-tertiary)', children: text })
  if (!sid) return note('Open a chat to see its context. A brand-new chat appears here after its first message.')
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

  return jsx(ScrollArea, {
    className: 'h-full',
    children: jsxs('div', {
      className: 'mx-auto max-w-5xl p-6',
      children: [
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
        jsx(Section, { title: 'System Prompt', children: jsx(SystemPrompt, { text: d.system_prompt }) }),
        jsx(Section, {
          title: 'Raw messages',
          right: jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: `${num(d.messages.length)} stored` }),
          children: jsx('div', {
            className: boxClass,
            children: d.messages.length
              ? d.messages.map(m => jsx(MessageRow, { sessionId: sid, message: m }, `${m.session_id}:${m.id}`))
              : jsx('div', { className: 'p-3 text-sm text-(--ui-text-tertiary)', children: 'No messages stored yet.' })
          })
        })
      ]
    })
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
