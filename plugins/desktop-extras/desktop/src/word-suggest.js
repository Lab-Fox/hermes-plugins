// Word Suggest: completion at the caret (Tab takes the first word; Up, then Left/Right and Enter pick any of
// them, like the Windows suggestion bar), spelling fixes on right-click, and words you use learned on this PC.
//
// build.py wraps this file in a function (see session-context.js for why), with the word list (WORDS) and
// engine.mjs above it. It is a function BODY: no imports, and it ends in `return`.
//
// init(storage) runs once at plugin load, so the engine and the learned words exist even while the feature is
// switched off: the settings page can still show the count and Forget them. start(scope) adds the listeners
// and contributions; the switch going off removes all of them, including the learning middleware.

// selected: the highlighted word while the keyboard is in the strip, -1 while typing.
// above: the strip is drawn above the line (Up moves into it) rather than below (Down does).
const EMPTY = { prefix: '', items: [], draft: '', selected: -1, above: true }
let state = EMPTY
let popup = null // one floating element on <body>: it must never push the message box around
const visible = () => !!popup && popup.style.display !== 'none' && state.items.length > 0
const clear = () => { state = EMPTY; if (popup) popup.style.display = 'none' }

// Storage keys live under this plugin's namespace (hermes.plugin.desktop-extras.*). The prefix keeps them
// apart from Session Context's keys; main.js copies the old word-suggest plugin's values into them once.
const KEY_LEARNED = 'wordSuggest.learned'
const KEY_BLOCK_MODE = 'wordSuggest.blockMode'
const KEY_TAB = 'wordSuggest.tabTakes' // 'hermes' | 'word': who gets Tab when both have a suggestion
const KEY_FIXES = 'wordSuggest.spellingFixes'
const KEY_TAUGHT = 'wordSuggest.taught' // words added to Hermes's spell checker, so Forget can take them out
let tabTakes = 'hermes'
let spellingFixes = true

let engine = null
let storage = null
// False between the switch going off and the next start. A refresh awaiting the draft when the switch goes
// off would otherwise draw the popup again after the feature was removed.
let active = false

const saveLearned = () => storage.set(KEY_LEARNED, engine.learnedCounts())

/** The message box in focus, or null: suggestions never fire in Settings fields or dialogs. */
function focusedEditor() {
  const el = document.activeElement
  return el && el.isContentEditable ? el : null
}

/** True when the caret sits at the very end of the box with nothing selected. Completion
 *  rewrites the end of the draft, so it must not run while the user edits the middle. */
function caretAtEnd(editor) {
  const selection = window.getSelection()
  if (!selection || !selection.isCollapsed || !selection.focusNode || !editor.contains(selection.focusNode)) return false
  const rest = document.createRange()
  rest.selectNodeContents(editor)
  rest.setStart(selection.focusNode, selection.focusOffset)
  return rest.toString().trim() === ''
}

async function refresh() {
  const editor = focusedEditor()
  if (!active || !editor) return clear()
  quietSystemSuggestions(editor)
  if (!caretAtEnd(editor)) return clear()
  const draft = await host.composer.getDraft(null)
  if (!active || typeof draft !== 'string') return clear()
  const { prefix, items } = engine.complete(draft)
  if (!items.length) return clear()
  // The same words as before keep their highlight (a refresh with nothing typed must not drop it).
  const same = prefix === state.prefix && items.join('\n') === state.items.join('\n')
  state = { prefix, items, draft, selected: same ? state.selected : -1, above: state.above }
  show(editor)
}

/** True while Hermes shows the rest of an earlier message as grey text in this box (Tab, Right and End take it). */
function hermesGhost(editor) {
  const ghost = document.querySelector?.('[data-slot="composer-history-ghost"]')
  return !!ghost && ghost.style.visibility !== 'hidden' && !!ghost.parentElement?.contains(editor)
}
const hermesHasTab = () => tabTakes === 'hermes' && hermesGhost(focusedEditor())

/** Where the caret is on screen; the box's own corner when the caret has no rectangle yet. */
function caretRect(editor) {
  const selection = window.getSelection()
  if (selection && selection.rangeCount) {
    const rect = selection.getRangeAt(0).getClientRects()[0]
    if (rect && (rect.top || rect.left)) return rect
  }
  const box = editor.getBoundingClientRect()
  return { left: box.left + 12, top: box.top, bottom: box.top + 20 }
}

function show(editor) {
  if (!popup) {
    popup = document.createElement('div')
    popup.setAttribute('data-word-suggest', '')
    popup.style.cssText =
      'position:fixed;z-index:2147483000;display:none;gap:2px;padding:3px;border-radius:8px;font-size:12px;' +
      'white-space:nowrap;background:var(--dt-background,Canvas);color:var(--ui-text-secondary,CanvasText);' +
      'border:1px solid var(--ui-stroke-secondary,GrayText);box-shadow:0 4px 14px rgb(0 0 0 / 0.35)'
    // mousedown, not click: the caret stays in the message box.
    popup.addEventListener('mousedown', event => {
      event.preventDefault()
      const index = event.target.closest?.('[data-index]')?.getAttribute('data-index')
      if (index != null) void accept(Number(index))
    })
    document.body.appendChild(popup)
  }
  draw()
  popup.style.display = 'flex'
  place(editor)
}

const hintStyle = 'margin-left:7px;opacity:0.55;font-size:10px'

/** The words, with the highlighted one marked and a hint saying which key takes it. */
function draw() {
  const { items, selected, above } = state
  const chosen = selected >= 0 ? selected : hermesHasTab() ? -1 : 0 // Tab is Hermes's: no word is marked
  const words = items.map((word, index) => {
    const item = document.createElement('span')
    item.setAttribute('data-index', String(index))
    item.style.cssText = 'padding:3px 9px;border-radius:5px;cursor:pointer'
    item.textContent = word
    if (index === chosen) {
      // Stronger while the keyboard is in the strip, so it is clear Enter takes this word.
      item.style.background = `color-mix(in srgb, var(--ui-accent, Highlight) ${selected >= 0 ? 45 : 22}%, transparent)`
      const hint = document.createElement('span')
      hint.textContent = selected >= 0 ? 'Enter' : 'Tab'
      hint.style.cssText = hintStyle
      item.appendChild(hint)
    }
    return item
  })
  if (selected < 0 && items.length > 1) {
    const arrow = document.createElement('span')
    arrow.textContent = above ? '↑' : '↓'
    arrow.title = `${above ? 'Up' : 'Down'} arrow, then Left/Right and Enter, picks another word`
    arrow.style.cssText = 'padding:3px 5px 3px 2px;opacity:0.55;font-size:10px;align-self:center'
    words.push(arrow)
  }
  popup.replaceChildren(...words)
}

/** Above the line being typed, like the Windows popup; below it when there is no room. Kept on screen. */
function place(editor) {
  const caret = caretRect(editor)
  const size = popup.getBoundingClientRect()
  const above = caret.top - size.height - 8 >= 4
  const top = above ? caret.top - size.height - 8 : caret.bottom + 8
  popup.style.top = `${Math.round(Math.max(4, Math.min(top, window.innerHeight - size.height - 4)))}px`
  popup.style.left = `${Math.round(Math.max(4, Math.min(caret.left, window.innerWidth - size.width - 4)))}px`
  if (above !== state.above) {
    // Up/Down follow the side the strip is on, and so does the arrow hint.
    state = { ...state, above }
    draw()
  }
}

/** Something scrolled or resized: the message box itself once a long message makes it scroll, or the chat
 *  while a reply streams in. Move the strip with the caret. Closing it here (as 2.0.0 did) made it vanish
 *  on every keystroke of a long message, because the box scrolls to keep the caret in view. */
function follow() {
  if (!visible()) return
  const editor = focusedEditor()
  if (!editor) return clear()
  place(editor)
}

/** One key press while the strip is up: stripKey in engine.mjs decides what each key does. */
function onKey(event) {
  if (!visible() || !focusedEditor() || event.isComposing) return
  const step = stripKey({ count: state.items.length, selected: state.selected, above: state.above, hermesTab: event.key === 'Tab' && hermesHasTab() }, event)
  if (!step) return
  if (step.handled) {
    // Before Hermes sees it: Enter must not send, Up must not recall the last message, Escape must not
    // stop the reply that is running.
    event.preventDefault()
    event.stopPropagation()
  }
  if (step.accept != null) return void accept(step.accept)
  if (step.dismiss) return clear()
  if (step.selected != null && step.selected !== state.selected) {
    state = { ...state, selected: step.selected }
    draw()
  }
}

// Windows draws its own suggestion popup, which cannot insert into this box, and it has no
// per-app switch. What it does respect is the KIND of field: it stays out of address, email
// and number fields. `inputmode` tells Windows which kind this box is; on a physical keyboard
// it changes nothing else. Which kind silences the popup is found by trying (Settings).
const BLOCK_MODES = ['url', 'email', 'numeric', 'off']
let blockMode = 'url'
const QUIET_NAMES = ['inputmode', 'autocomplete', 'autocorrect']
const quieted = new Map() // editor -> the attribute values it had before
function quietSystemSuggestions(editor) {
  if (!quieted.has(editor)) quieted.set(editor, Object.fromEntries(QUIET_NAMES.map(name => [name, editor.getAttribute(name)])))
  const want = blockMode === 'off' ? quieted.get(editor) : { inputmode: blockMode, autocomplete: 'off', autocorrect: 'off' }
  for (const name of QUIET_NAMES) {
    if (want[name] == null) editor.removeAttribute(name)
    else if (editor.getAttribute(name) !== want[name]) editor.setAttribute(name, want[name])
  }
}
function restoreSystemSuggestions() {
  for (const [editor, before] of quieted) {
    for (const [name, value] of Object.entries(before)) {
      if (value == null) editor.removeAttribute(name)
      else editor.setAttribute(name, value)
    }
  }
  quieted.clear()
}

async function accept(index) {
  const { prefix, items, draft } = state
  const word = items[index]
  if (!word) return
  clear()
  // Re-read: a keystroke may have landed since the strip was drawn.
  const live = await host.composer.getDraft(null)
  if (!active || live !== draft) return
  const done = await host.composer.setDraft(null, applyCompletion(draft, prefix, word))
  if (done) host.composer.focus(null)
}

/** The Word Suggest part of the Settings → Plugins → Desktop Extras page. The on/off switch itself is the
 *  feature switch in main.js; it replaced the old "Suggest words at the cursor" switch. */
function Settings({ on }) {
  const [count, setCount] = useState(engine.learnedSize())
  const [mode, setMode] = useState(blockMode)
  const [tab, setTab] = useState(tabTakes)
  const [fixes, setFixes] = useState(spellingFixes)
  return jsxs('div', {
    className: `flex flex-col gap-4 pt-2 text-sm ${on ? '' : 'opacity-60'}`,
    children: [
      jsx(KeyHelp, {}),
      jsxs('div', {
        className: 'flex items-center gap-3',
        children: [
          jsx('span', { className: 'text-(--ui-text-secondary)', children: `${count} of your own words learned (kept on this PC only).` }),
          jsx(Button, {
            variant: 'outline', size: 'sm', disabled: !count,
            onClick: () => { engine.forget(); saveLearned(); untrain(); setCount(0) },
            children: 'Forget them'
          })
        ]
      }),
      jsxs('div', {
        className: 'flex flex-col gap-2',
        children: [
          jsx('span', { children: 'When Hermes also shows an earlier message in grey, Tab takes' }),
          jsx('div', {
            className: 'flex flex-wrap gap-2',
            children: [['hermes', 'The grey message'], ['word', 'The first word']].map(([name, text]) =>
              jsx(Button, {
                variant: name === tab ? 'default' : 'outline', size: 'sm',
                onClick: () => { tabTakes = name; storage.set(KEY_TAB, name); setTab(name) }, children: text
              }, name))
          }),
          jsx('span', {
            className: 'text-xs text-(--ui-text-tertiary)',
            children: 'Both stay reachable: → or End always takes the grey message, and ↑ then Enter always takes a word.'
          })
        ]
      }),
      jsx(ToggleRow, {
        label: 'Spelling fixes on right-click',
        description: 'Hermes has its own fixes when Windows knows the language. Turn these off if you see both.',
        checked: fixes,
        onChange: on => { spellingFixes = on; storage.set(KEY_FIXES, on); setFixes(on) }
      }),
      jsxs('div', {
        className: 'flex flex-col gap-2',
        children: [
          jsx('span', { children: 'Hide the Windows suggestion popup in Hermes only' }),
          jsx('div', {
            className: 'flex flex-wrap gap-2',
            children: BLOCK_MODES.map(name =>
              jsx(Button, {
                variant: name === mode ? 'default' : 'outline', size: 'sm',
                onClick: () => { blockMode = name; storage.set(KEY_BLOCK_MODE, name); setMode(name) },
                children: name === 'off' ? 'Off' : `Method: ${name}`
              }, name)
            )
          }),
          jsx('span', {
            className: 'text-xs text-(--ui-text-tertiary)',
            children: 'If the Windows popup still shows, try the next method, then click in the message box and type. Windows settings are not touched.' +
              (on ? '' : ' Applies while Word Suggest is on.')
          })
        ]
      }),
      jsx('div', {
        className: 'text-xs text-(--ui-text-tertiary)',
        children: 'Nothing in your message is ever changed unless you pick a word.'
      })
    ]
  })
}

const KEYS = [
  ['Tab', 'take the first word (or Hermes\'s grey text, when it shows some: see below)'],
  ['↑ Up', 'move into the suggestions (↓ Down when they show below the line)'],
  ['← →', 'pick another word'],
  ['Enter or Space', 'take the picked word (Enter does not send while a word is picked)'],
  ['Esc or ↓', 'back to typing; Esc again hides the suggestions'],
  ['Right-click a word', 'spelling fixes, or "Add to my words"']
]

function KeyHelp() {
  return jsxs('div', {
    className: 'flex flex-col gap-1.5',
    children: [
      jsx('span', { children: 'How to use: just type in the message box. Suggestions appear above the word you are typing.' }),
      jsx('div', {
        className: 'grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-xs',
        children: KEYS.flatMap(([key, what]) => [
          jsx('kbd', { className: 'font-mono text-(--ui-text-secondary)', children: key }, `k${key}`),
          jsx('span', { className: 'text-(--ui-text-tertiary)', children: what }, `w${key}`)
        ])
      })
    ]
  })
}

/** Hermes's own spell checker learns the word too, so it stops underlining it. Older Hermes: nothing happens. */
function train(word) {
  void Promise.resolve(host.spellcheck?.addWord?.(word)).then(ok => {
    if (ok) storage.set(KEY_TAUGHT, [...new Set([...taught(), word])].slice(-MAX_LEARNED))
  }).catch(() => {})
}
const taught = () => { const list = storage.get(KEY_TAUGHT, []); return Array.isArray(list) ? list : [] }
function untrain() {
  for (const word of taught()) void Promise.resolve(host.spellcheck?.removeWord?.(word)).catch(() => {})
  storage.set(KEY_TAUGHT, [])
}

/** 1.x and 2.0 could store a pasted key as a word sent once. Take such entries out of both storages. */
function purgeSecrets(learned) {
  if (Object.keys(learned).some(looksSecret)) saveLearned()
  try {
    const key = `${LEGACY_PREFIX}learned`
    const old = JSON.parse(window.localStorage.getItem(key) || '{}')
    const clean = Object.fromEntries(Object.entries(old).filter(([word]) => !looksSecret(word)))
    if (Object.keys(clean).length !== Object.keys(old).length) window.localStorage.setItem(key, JSON.stringify(clean))
  } catch {}
}

function init(pluginStorage) {
  storage = pluginStorage
  const savedMode = storage.get(KEY_BLOCK_MODE, 'url')
  blockMode = BLOCK_MODES.includes(savedMode) ? savedMode : 'url'
  tabTakes = storage.get(KEY_TAB, 'hermes') === 'word' ? 'word' : 'hermes'
  spellingFixes = storage.get(KEY_FIXES, true) !== false
  const learned = storage.get(KEY_LEARNED, {})
  // Bad saved data must cost only the learned words, never the plugin (and with it Session Context).
  const plain = learned && typeof learned === 'object' && !Array.isArray(learned) ? learned : {}
  try {
    engine = createEngine(WORDS, plain)
  } catch (error) {
    console.warn('[desktop-extras] Word Suggest: learned words were unreadable and were reset', error)
    engine = createEngine(WORDS, {})
  }
  purgeSecrets(plain)
}

function start(scope) {
  active = true
  let timer = null
  const schedule = () => {
    if (timer) timer()
    timer = scope.setTimeout(() => { timer = null; void refresh() }, 70) // after Hermes painted its own suggestion
  }
  scope.addEventListener(document, 'input', schedule, true)
  scope.addEventListener(document, 'selectionchange', schedule)
  scope.addEventListener(document, 'focusout', clear, true)
  scope.addEventListener(document, 'keydown', onKey, true)
  scope.addEventListener(window, 'resize', follow)
  scope.addEventListener(document, 'scroll', follow, true)
  // Switching off hands the message box back to Windows exactly as it was.
  scope.onDispose(() => { active = false; restoreSystemSuggestions(); popup?.remove(); popup = null; state = EMPTY })

  scope.registerMany([
    {
      id: 'words-learn',
      area: 'composer.middleware',
      // Passes every message through untouched; it only counts the words you used: `userText` when another
      // plugin added a note for the agent to `text`.
      data: { handler: draft => { try { if (engine.learn(draft.userText ?? draft.text)) saveLearned() } catch {} clear(); return draft } }
    },
    {
      id: 'words-spelling',
      area: 'composer.contextMenu',
      data: {
        items: ({ word }) => {
          if (!word) return []
          const fixes = spellingFixes ? engine.corrections(word) : []
          if (!fixes.length && engine.known(word)) return []
          return [
            ...fixes.map(fix => ({ label: fix, onSelect: action => action.replaceWord(fix) })),
            { label: `Add "${word.slice(0, 40)}" to my words`, onSelect: () => { engine.add(word); saveLearned(); train(word) } }
          ].slice(0, 6)
        }
      }
    }
  ])
}

return { init, start, Settings }
