import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import test from 'node:test'
import { gzipSync } from 'node:zlib'
import { check, privateEntries } from '../scripts/check_output.mjs'
import { config, scriptHashes } from '../scripts/firebase_config.mjs'

const rules = JSON.parse(readFileSync(new URL('../forbidden.json', import.meta.url), 'utf8'))

function folder(files) {
  const dir = mkdtempSync(join(tmpdir(), 'docs-'))
  for (const [path, content] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, path)), { recursive: true })
    writeFileSync(join(dir, path), content)
  }
  return dir
}

// Made-up words, never the real list
const list = () => privateEntries(join(folder({ list: 'Zebrafish\n\nblue  mango\nquokka\n' }), 'list'))

test('public patterns are found in text, attributes and highlighted code', () => {
  const dist = folder({
    'a.html': '<p><span>github.com/</span><span>joeflack4</span></p><img alt="x@example.org">',
    'd.txt': 'github.com/joeflack4/MultiPaaS-private',
    'b.json': '{"at": "https://thing-abc.us.run.app and \\u004aoe"}',
    'c.txt': 'cool-name-123456 projects/42 /Users/someone issue #7 CarePath',
  })
  const found = check(dist, rules, list()).join('\n')
  for (const name of ['link to another repo of ours', 'email address', 'Cloud Run', 'name of a person', 'GCP project id', 'GCP project number', 'path on a computer', 'ticket number', 'name of a project'])
    assert.match(found, new RegExp(name))
  assert.deepEqual(check(folder({ 'ok.html': '<p>Joel and joey are fine, and github.com/joeflack4/MultiPaaS/issues</p>', 'b.html': '' }), rules, list()), [])
})

test('private entries are found everywhere, and never printed', () => {
  const dist = folder({
    'alt.html': '<img alt="a ZEBRAFISH here">',
    'meta.html': '<meta name="description" content="Blue\n   Mango">',
    'code.html': '<div>pre<span>quok</span><span>ka</span>s</div>',
    'x.svg': '<svg><title>zebrafish</title></svg>',
    'quokka-folder/page.css': '',
    'pagefind/fragment/en_1.pf_fragment': gzipSync('pagefind_dcd{"content":"the blue mango"}'),
    'pagefind/index/en_1.pf_index': gzipSync(Buffer.from('\x82\x69zebrafish', 'latin1')),
    'e.js': 'const a = "Quokka"',
  })
  const found = check(dist, rules, list())
  const all = found.join('\n')
  assert.doesNotMatch(all, /zebrafish|mango|quokka/i)
  for (const file of ['alt.html: line 1', 'meta.html: line 3', 'code.html: line 4', 'x.svg: line 1', '[private]-folder: line 4', 'en_1.pf_fragment: line 3', 'en_1.pf_index: line 1', 'e.js: line 4'])
    assert.ok(all.includes(file), file)
})

test('a missing or empty list fails', () => {
  assert.throws(() => privateEntries(join(folder({}), 'none')), /missing/)
  assert.throws(() => privateEntries(join(folder({ list: '\n  \n' }), 'list')), /empty/)
})

test('the allowlist needs a reason', () => {
  const dist = folder({ 'a.txt': 'x@example.org' })
  assert.throws(() => check(dist, { ...rules, allow: [{ pattern: 'email address', match: 'x@example.org' }] }, list()), /reason/)
  assert.deepEqual(check(dist, { ...rules, allow: [{ pattern: 'email address', match: 'x@example.org', reason: 'an example' }] }, list()), [])
})

test('the noindex setting and the script hashes reach firebase.json', () => {
  const hashes = scriptHashes(['<script>a()</script><script src="x.js"></script><script type="application/json">{}</script>'])
  assert.equal(hashes.length, 1)
  const header = (settings) => JSON.stringify(config(settings, hashes).hosting.headers)
  assert.match(header({ searchEngines: false }), /X-Robots-Tag/)
  assert.doesNotMatch(header({ searchEngines: true }), /X-Robots-Tag/)
})
