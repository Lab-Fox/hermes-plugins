// Run from the plugin folder:  node --test tests/
// Ported unchanged from word-suggest's src/engine.test.mjs; only the paths moved (the engine and word list
// now live in desktop/src/).
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

import { applyCompletion, createEngine, editDistance, isCommandDraft, learnable, stripKey, trailingWord } from '../desktop/src/engine.mjs'

const WORDS = readFileSync(new URL('../desktop/src/words.txt', import.meta.url), 'utf8').trim()
const engine = () => createEngine(WORDS)

test('completes the word being typed, most common first', () => {
  const { prefix, items } = engine().complete('please expl')
  assert.equal(prefix, 'expl')
  assert.equal(items.length, 3)
  assert.ok(items.includes('explain'), items.join())
  assert.ok(items.every(w => w.startsWith('expl') && w !== 'expl'))
})

test('keeps the capital you typed', () => {
  assert.ok(engine().complete('Becau').items.includes('Because'))
})

test('offers nothing after a space, for one letter, in commands or @-references', () => {
  const e = engine()
  assert.deepEqual(e.complete('hello ').items, [])
  assert.deepEqual(e.complete('h').items, [])
  assert.deepEqual(e.complete('/keys mod').items, [])
  assert.deepEqual(e.complete('look at @fil').items, [])
})

test('the dictionary never completes paths, numbers or dotted names', () => {
  const e = engine()
  assert.deepEqual(e.complete('open src/app').items, [])
  assert.deepEqual(e.complete('version v4.1').items, [])
})

test('accepting replaces only the unfinished word and adds a space', () => {
  assert.equal(applyCompletion('please expl', 'expl', 'explain'), 'please explain ')
})

test('fixes common typos and leaves known words alone', () => {
  const e = engine()
  assert.equal(e.corrections('teh')[0], 'the')
  assert.equal(e.corrections('recieve')[0], 'receive')
  assert.equal(e.corrections('Becuase')[0], 'Because')
  assert.deepEqual(e.corrections('because'), [])
  assert.deepEqual(e.corrections('v4.1'), [])
})

test('learns your own terms after the second use and suggests them first', () => {
  const e = engine()
  e.learn('switch to deepseek-v4.1-flash please')
  assert.deepEqual(e.complete('use deeps').items.filter(w => w.startsWith('deepseek')), [])
  e.learn('deepseek-v4.1-flash again')
  assert.equal(e.complete('use deeps').items[0], 'deepseek-v4.1-flash')
  assert.ok(e.known('deepseek-v4.1-flash'))
})

test('learning skips dictionary words, code, paths and links', () => {
  assert.deepEqual(learnable('run `npm install` in C:\\Users\\x and see https://example.com/a, then NanoGPT.'), ['then', 'NanoGPT'])
  const e = engine()
  assert.equal(e.learn('then because'), false)
})

test('add makes a word known at once; forget clears everything learned', () => {
  const e = engine()
  e.add('Hermes')
  assert.ok(e.known('hermes'))
  assert.deepEqual(e.corrections('Hermes'), [])
  e.forget()
  assert.equal(e.learnedSize(), 0)
})

test('helpers', () => {
  assert.equal(trailingWord('a (wor'), 'wor')
  assert.equal(trailingWord('done.'), '')
  assert.ok(isCommandDraft('  /model'))
  assert.equal(editDistance('teh', 'the', 2), 1)
  assert.equal(editDistance('abcdef', 'uvwxyz', 2), 3)
})

test('a very long message still completes the word at its end', () => {
  const long = 'I want the plugin to describe things in detail. '.repeat(400) + 'and then expl'
  assert.ok(long.length > 19000)
  const { prefix, items } = engine().complete(long)
  assert.equal(prefix, 'expl')
  assert.ok(items.includes('explain'), items.join())
  // Many lines too (Shift+Enter between paragraphs).
  assert.equal(engine().complete('first line\n'.repeat(500) + 'secon').prefix, 'secon')
})

test('a token longer than the look-back window is not taken for a word', () => {
  assert.equal(trailingWord('see ' + 'a'.repeat(300)), '')
  assert.equal(trailingWord('x'.repeat(300) + ' hello'), 'hello')
})

const key = (k, mods = {}) => ({ key: k, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...mods })
const typing = { count: 3, selected: -1, above: true }
const picking = sel => ({ count: 3, selected: sel, above: true })

test('arrow keys: Up moves into the strip, Left/Right walk it, Enter/Space/Tab take the word', () => {
  assert.deepEqual(stripKey(typing, key('ArrowUp')), { selected: 0, handled: true })
  assert.deepEqual(stripKey(picking(0), key('ArrowRight')), { selected: 1, handled: true })
  assert.deepEqual(stripKey(picking(0), key('ArrowLeft')), { selected: 2, handled: true }) // wraps
  assert.deepEqual(stripKey(picking(2), key('ArrowRight')), { selected: 0, handled: true })
  assert.deepEqual(stripKey(picking(1), key('Enter')), { accept: 1, handled: true })
  assert.deepEqual(stripKey(picking(2), key(' ')), { accept: 2, handled: true })
  assert.deepEqual(stripKey(picking(2), key('Tab')), { accept: 2, handled: true })
  assert.deepEqual(stripKey(typing, key('Tab')), { accept: 0, handled: true })
})

test('arrow keys: leaving the strip, and keys that stay the message box\'s', () => {
  assert.deepEqual(stripKey(picking(1), key('ArrowDown')), { selected: -1, handled: true })
  assert.deepEqual(stripKey(picking(1), key('Escape')), { selected: -1, handled: true })
  assert.deepEqual(stripKey(typing, key('Escape')), { dismiss: true, handled: true })
  // Typing on from the strip: the letter reaches the box, the highlight goes.
  assert.deepEqual(stripKey(picking(1), key('a')), { selected: -1, handled: false })
  // While typing, Enter sends, Left/Right/Down move the caret, Shift+Tab is focus: none are taken.
  for (const k of ['Enter', 'ArrowLeft', 'ArrowRight', 'ArrowDown', ' ', 'a']) assert.equal(stripKey(typing, key(k)), null, k)
  assert.equal(stripKey(typing, key('Tab', { shiftKey: true })), null)
  assert.equal(stripKey(typing, key('ArrowUp', { ctrlKey: true })), null)
  assert.equal(stripKey(picking(0), key('Shift')), null) // holding Shift keeps the pick
  assert.equal(stripKey({ count: 0, selected: -1, above: true }, key('Tab')), null)
})

test('arrow keys: a strip drawn below the line is entered with Down and left with Up', () => {
  const below = { count: 2, selected: -1, above: false }
  assert.equal(stripKey(below, key('ArrowUp')), null)
  assert.deepEqual(stripKey(below, key('ArrowDown')), { selected: 0, handled: true })
  assert.deepEqual(stripKey({ ...below, selected: 0 }, key('ArrowUp')), { selected: -1, handled: true })
})

test('a pasted key is never learned, and one stored by an older version is dropped', async () => {
  const { looksSecret } = await import('../desktop/src/engine.mjs')
  const fake = (...parts) => parts.join('') // split, so a secret scanner does not trip over this file
  const keys = [fake('sk-', 'proj-a1B2c3D4e5F6g7H8'), fake('gh', 'p_16C7e42F292c6912E7710c83'), fake('AIza', 'SyD3kF8s2Lq9XzP1'),
    fake('nvapi-', 'x9Yk2LmP4qR7'), 'Zk39fjQ2mv81LxP0', 'f47ac10b-58cc-4372-a567-0e02b2c3d479', 'e3b0c44298fc1c149afb']
  for (const key of keys) assert.ok(looksSecret(key), key)
  for (const word of ['NanoGPT', 'deepseek-v4.1-flash-1017', 'minimax-m4', 'gpt-5.6', 'Qwen3-235B-A22B', 'kimi-k2.6', 'Lab-Fox',
    'internationalization', 'key-value', 'token-count', 'sk-learn', 'v2.1.0', 'NousResearch']) assert.ok(!looksSecret(word), word)

  const engine = createEngine('the and', { [keys[4]]: 2, NanoGPT: 2 })
  assert.deepEqual(engine.learnedCounts(), { NanoGPT: 2 })
  engine.learn(`here is my key ${keys[0]} thanks`)
  assert.ok(!Object.keys(engine.learnedCounts()).some(word => word.includes('a1B2')))
})

test('Tab is left to Hermes while it shows its own grey text; the words stay one Up away', () => {
  const strip = { count: 3, selected: -1, above: true, hermesTab: true }
  assert.equal(stripKey(strip, { key: 'Tab' }), null)
  assert.equal(stripKey(strip, { key: 'ArrowRight' }), null)
  assert.deepEqual(stripKey(strip, { key: 'ArrowUp' }), { selected: 0, handled: true })
  assert.deepEqual(stripKey({ ...strip, selected: 1 }, { key: 'Tab' }), { accept: 1, handled: true })
  assert.deepEqual(stripKey({ ...strip, hermesTab: false }, { key: 'Tab' }), { accept: 0, handled: true })
})
