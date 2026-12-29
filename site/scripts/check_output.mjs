/** Fails the build if the finished site holds something that mustn't be public. */
import { globSync, readFileSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { gunzipSync } from 'node:zlib'
import { parse } from 'parse5'

// Elements that don't break a word. Highlighted code splits words into spans, which are joined again
const INLINE = new Set('a abbr b bdi bdo cite code em i kbd mark q s samp small span strong sub sup time u var wbr'.split(' '))

/** A page's text, its attributes and its comments, as a browser reads them. */
export function readable(html) {
  const text = []
  const rest = []
  const visit = (node) => {
    if (node.nodeName === '#text') text.push(node.value)
    else if (node.nodeName === '#comment') rest.push(node.data)
    else {
      const block = !INLINE.has(node.nodeName)
      for (const { value } of node.attrs ?? []) rest.push(value)
      if (block) text.push('\n')
      for (const child of node.childNodes ?? []) visit(child)
      if (node.content) visit(node.content)
      if (block) text.push('\n')
    }
  }
  visit(parse(html))
  return `${text.join('')}\n${rest.join('\n')}`
}

/** Where the private list is: one entry a line. It stays on this computer, and nothing of it is ever printed. */
export const privateList = (env = process.env) => env.DOCS_PRIVATE_WORDS_FILE || join(homedir(), '.config/multipaas/docs-private-words')

/** Case, runs of whitespace and curly quotes don't count. \x7f is how a copy button's text marks a new line. */
const normal = (text) => text.replace(/[’‘]/g, "'").replace(/[“”]/g, '"').replace(/[\s\x7f]+/g, ' ').toLowerCase()

/** The entries with their line numbers. A missing or empty list fails. */
export function privateEntries(path) {
  let text
  try {
    text = readFileSync(path, 'utf8')
  } catch {
    throw new Error(`check_output: the private list is missing: ${path}`)
  }
  const entries = text.split('\n').map((line, i) => ({ line: i + 1, entry: normal(line).trim() })).filter((e) => e.entry)
  if (!entries.length) throw new Error(`check_output: the private list is empty: ${path}`)
  return entries
}

const escape = (word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** Every string in a JSON text, with its escapes read. */
function strings(json) {
  const found = []
  try {
    JSON.parse(json, (key, value) => (found.push(key, typeof value === 'string' ? value : ''), value))
  } catch {
    // Not JSON after all: it was looked at as written
  }
  return found
}

/** What a file holds, or '' for a font, an image or a program. Pagefind's index is compressed, so it's unpacked. */
function contents(dist, file) {
  if (/\.(wasm|pagefind|woff2?|ttf|png|jpe?g|gif|webp|avif|ico|mp4)$/i.test(file)) return ''
  const bytes = readFileSync(join(dist, file))
  const raw = (bytes[0] === 0x1f && bytes[1] === 0x8b ? gunzipSync(bytes) : bytes).toString('utf8')
  const parts = [raw]
  if (file.endsWith('.html')) parts.push(readable(raw))
  // Pagefind's fragments start with a marker before their JSON
  if (/\.(json|webmanifest|pf_fragment)$/.test(file)) parts.push(...strings(raw.slice(Math.max(0, raw.indexOf('{')))))
  if (/%[0-9a-f]{2}/i.test(raw)) parts.push(raw.replace(/%([0-7][0-9a-f])/gi, (_, hex) => String.fromCharCode(parseInt(hex, 16))))
  return parts.join('\n')
}

/** Returns one line for each problem in `dist`. */
export function check(dist, { patterns, allow = [] }, entries) {
  // An entry of `allow` names a pattern, says why, and limits it to a match, to files (a regex), or both
  for (const a of allow) if (!a.reason || !a.pattern || !(a.match || a.files)) throw new Error('Each entry of `allow` needs pattern, reason, and match or files')
  // Takes private entries out of anything that is printed, including file names and what a pattern matched
  const hide = entries.map(({ entry }) => new RegExp(entry.split(' ').map(escape).join('\\s+'), 'gi'))
  const hidden = (line) => hide.reduce((text, regex) => text.replace(regex, '[private]'), line)
  const problems = new Set()
  for (const file of globSync('**/*', { cwd: dist })) {
    // The name counts too, of folders as well
    const content = `${file}\n${statSync(join(dist, file)).isFile() ? contents(dist, file) : ''}`
    for (const { name, regex, flags = '' } of patterns)
      for (const [match] of content.matchAll(new RegExp(regex, `${flags}g`))) {
        const allowed = allow.some((a) => a.pattern === name && (!a.match || a.match === match) && (!a.files || new RegExp(a.files).test(file)))
        if (!allowed) problems.add(hidden(`${file}: ${name}: ${match}`))
      }
    const read = normal(content)
    for (const { line, entry } of entries) if (read.includes(entry)) problems.add(`${hidden(file)}: line ${line} of the private list`)
  }
  return [...problems]
}

function main() {
  const site = join(import.meta.dirname, '..')
  const entries = privateEntries(privateList())
  const rules = JSON.parse(readFileSync(join(site, 'forbidden.json'), 'utf8'))
  const problems = check(join(site, 'dist'), rules, entries)
  if (problems.length) {
    console.error(`check_output: ${problems.length} problems:\n  ${problems.join('\n  ')}`)
    process.exit(1)
  }
  console.log(`check_output: clean, with ${entries.length} private entries checked`)
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) main()
