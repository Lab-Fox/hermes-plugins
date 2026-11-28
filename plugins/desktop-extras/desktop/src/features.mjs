// Feature switching and the one-time import of the old Word Suggest data. Pure functions, no DOM, no imports.
// build.py copies this file into plugin.js (minus the `export` keywords); tests/desktop.test.mjs imports it
// as is.

/**
 * A stand-in for `ctx` that one feature registers through, so that feature can be switched off on its own.
 *
 * The host only removes a plugin's registrations all at once (on disable or unload), but every ctx call
 * returns its own disposer. This keeps those disposers per feature: `stop()` runs this feature's, newest
 * first, and leaves the other feature alone. Through the scope each disposer runs at most once: the
 * registry removes by id, so a stale second call (stop() twice, a timer cancelled after stop) would remove
 * the contribution a later start registered under the same id. The host also keeps its own copy of every
 * disposer and runs them all on unload; that is harmless, because then everything goes anyway.
 */
export function createFeatureScope(ctx, onError = () => {}) {
  const live = new Set()

  const track = dispose => {
    const once = () => {
      if (!live.delete(once)) return
      dispose()
    }
    live.add(once)
    return once
  }

  const scope = {
    rest: ctx.rest,
    storage: ctx.storage,
    register: c => track(ctx.register(c)),
    registerMany: cs => track(ctx.registerMany(cs)),
    addEventListener: (target, type, listener, options) => track(ctx.addEventListener(target, type, listener, options)),
    setTimeout: (fn, ms) => {
      // Word Suggest takes a timer per keystroke. A timer that has fired leaves the set, or the set would
      // grow for as long as the feature stays on.
      let entry = null
      const cancel = ctx.setTimeout(() => {
        if (entry) live.delete(entry)
        fn()
      }, ms)
      entry = track(cancel)
      return entry
    },
    onDispose: fn => void track(fn)
  }

  const stop = () => {
    for (const dispose of [...live].reverse()) {
      try {
        dispose()
      } catch (error) {
        onError(error) // one broken cleanup must not leave the rest of the feature behind
      }
    }
  }

  return { scope, stop, size: () => live.size }
}

// Before 2.0, Word Suggest was its own plugin, so ctx.storage kept its data under that plugin's id. Hermes
// Desktop's ctx.storage is localStorage with keys "hermes.plugin.<id>.<key>" holding JSON
// (apps/desktop/src/contrib/plugin.ts, createPluginStorage), and ctx.storage only reaches its own plugin's
// keys, so the old keys are read straight from localStorage.
export const LEGACY_PREFIX = 'hermes.plugin.word-suggest.'
/** Old key (in the word-suggest namespace) -> new key (in this plugin's namespace). */
export const LEGACY_KEYS = {
  learned: 'wordSuggest.learned',
  enabled: 'wordSuggest.enabled',
  blockMode: 'wordSuggest.blockMode'
}
export const IMPORTED_FLAG = 'wordSuggest.importedLegacy'

const isEmpty = value =>
  value === undefined || value === null ||
  (typeof value === 'object' && !Array.isArray(value) && Object.keys(value).length === 0)

/**
 * Copy the old plugin's learned words and settings into this plugin's storage, once.
 *
 * A value is copied only when the new key is empty, so nothing changed under 2.0 is overwritten. The old
 * keys are left in place, so going back to the old plugin still finds its data. The flag makes this run
 * once: if the old plugin is still installed and keeps learning, those later words are not copied again.
 * `readRaw(key)` returns the raw stored string or null (window.localStorage.getItem in the app). Returns the
 * old key names that were copied.
 */
export function importLegacyWordSuggest(storage, readRaw) {
  if (storage.get(IMPORTED_FLAG, false)) return []
  const copied = []
  for (const [oldKey, newKey] of Object.entries(LEGACY_KEYS)) {
    let raw = null
    try {
      raw = readRaw(LEGACY_PREFIX + oldKey)
    } catch {
      // Storage the app cannot read (a private window, blocked site data) has nothing to import.
    }
    if (raw == null) continue
    let value
    try {
      value = JSON.parse(raw)
    } catch {
      continue // ctx.storage.get would have read a malformed value as absent too
    }
    if (!isEmpty(storage.get(newKey, undefined))) continue
    storage.set(newKey, value)
    copied.push(oldKey)
  }
  storage.set(IMPORTED_FLAG, true)
  return copied
}
