// A small, safe Markdown renderer, and what the robot, the desk and the help pages share.
// Text from documents and models is only ever put in as text: there is no innerHTML here.
// Nothing here touches the page when the module is loaded, so node can import it for tests.

// ---------------------------------------------------------------- Markdown: text to a tree

const DEPTH = 8          // how deep quotes, lists and emphasis may nest
const REACH = 3000       // how far a bracket or an emphasis mark may look for its partner

/** A link or image address that is safe to use, or null. */
export function safeUrl(url, { image = false } = {}) {
  const href = String(url ?? '').trim()
  // No spaces, control characters or backslashes: browsers read those in surprising ways.
  if (!href || /[\u0000-\u0020\u007f-\u00a0\u2028\u2029\\]/.test(href)) return null
  if (/^https?:\/\/[^/]/i.test(href)) return { href, external: true }
  if (href.startsWith('/') && !href.startsWith('//')) return { href, external: false }
  if (!image && href.startsWith('#')) return { href, external: false }
  if (!image && /^mailto:[^/]/i.test(href)) return { href, external: false }
  return null
}

function closing(text, from, open, close) {
  let depth = 0
  const end = Math.min(text.length, from + REACH)
  for (let i = from; i < end; i++) {
    const c = text[i]
    if (c === '\\') { i++; continue }
    if (c === open) depth++
    else if (c === close && --depth === 0) return i
  }
  return -1
}

/** `(address "title")` starting at `from`. */
function target(text, from) {
  if (text[from] !== '(') return null
  const end = closing(text, from, '(', ')')
  if (end < 0) return null
  const inside = text.slice(from + 1, end).trim()
  const match = /^(<[^>]*>|\S*)(?:\s+(?:"[^"]*"|'[^']*'))?$/.exec(inside)
  if (!match) return null
  return { url: match[1].replace(/^<|>$/g, ''), end: end + 1 }
}

function findMark(text, from, mark) {
  const end = Math.min(text.length, from + REACH)
  for (let i = from; i < end; i++) {
    if (text[i] === '\\') { i++; continue }
    if (text[i] === '`') {
      const ticks = /^`+/.exec(text.slice(i))[0]
      const stop = text.indexOf(ticks, i + ticks.length)
      i = (stop < 0 ? i : stop) + ticks.length - 1
      continue
    }
    if (!text.startsWith(mark, i) || i === from || /\s/.test(text[i - 1])) continue
    if (mark[0] === '_' && /\w/.test(text[i + mark.length] ?? '')) continue
    if (mark.length === 1 && (text[i + 1] === mark || text[i - 1] === mark)) { if (text[i + 1] === mark) i++; continue }
    // In `**a *b***` the strong one closes at the end of the run.
    while (mark.length === 2 && text[i + 2] === mark[0]) i++
    return i
  }
  return -1
}

export function parseInline(text, depth = 0) {
  const out = []
  let plain = ''
  const push = node => { if (plain) { out.push({ type: 'text', text: plain }); plain = '' } if (node) out.push(node) }
  if (depth > DEPTH) return [{ type: 'text', text }]

  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (c === '\\' && i + 1 < text.length && /[!-/:-@[-`{-~]/.test(text[i + 1])) { plain += text[++i]; continue }
    if (c === '\n') {
      if (/ {2,}$/.test(plain) || plain.endsWith('\\')) { plain = plain.replace(/( +|\\)$/, ''); push({ type: 'break' }) }
      else plain += ' '
      continue
    }
    if (c === '`') {
      const ticks = /^`+/.exec(text.slice(i))[0]
      let stop = text.indexOf(ticks, i + ticks.length)
      while (stop >= 0 && text[stop + ticks.length] === '`') stop = text.indexOf(ticks, stop + ticks.length + 1)
      if (stop >= 0) {
        push({ type: 'code', text: text.slice(i + ticks.length, stop).replace(/\n/g, ' ').replace(/^ (.+) $/, '$1') })
        i = stop + ticks.length - 1
      } else { plain += ticks; i += ticks.length - 1 }
      continue
    }
    if (c === '[' || (c === '!' && text[i + 1] === '[')) {
      const image = c === '!'
      const open = image ? i + 1 : i
      const close = closing(text, open, '[', ']')
      if (close > 0) {
        const label = text.slice(open + 1, close)
        const to = target(text, close + 1)
        if (to) {
          const safe = safeUrl(to.url, { image })
          if (image) push(safe ? { type: 'image', src: safe.href, alt: label } : { type: 'text', text: label })
          else if (safe) push({ type: 'link', href: safe.href, external: safe.external, children: parseInline(label, depth + 1) })
          else for (const node of parseInline(label, depth + 1)) push(node)
          i = to.end - 1
          continue
        }
        if (!image && /^\d{1,3}$/.test(label)) { push({ type: 'cite', n: Number(label) }); i = close; continue }
      }
    }
    if (c === '<') {
      const auto = /^<((?:https?:\/\/|mailto:)[^\s<>]+)>/i.exec(text.slice(i, i + REACH))
      const safe = auto && safeUrl(auto[1])
      if (safe) {
        push({ type: 'link', href: safe.href, external: safe.external, children: [{ type: 'text', text: auto[1].replace(/^mailto:/i, '') }] })
        i += auto[0].length - 1
        continue
      }
    }
    if (c === '*' || c === '_' || (c === '~' && text[i + 1] === '~')) {
      const intraword = c === '_' && /\w/.test(text[i - 1] ?? '')
      const double = text[i + 1] === c
      const mark = double ? c + c : c
      const next = text[i + mark.length]
      if (!intraword && next !== undefined && !/\s/.test(next)) {
        const stop = findMark(text, i + mark.length, mark)
        if (stop > 0) {
          const type = c === '~' ? 'del' : double ? 'strong' : 'em'
          push({ type, children: parseInline(text.slice(i + mark.length, stop), depth + 1) })
          i = stop + mark.length - 1
          continue
        }
      }
      plain += mark; i += mark.length - 1
      continue
    }
    plain += c
  }
  push()
  return out
}

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`]*)$/
const HEADING = /^ {0,3}(#{1,6})(?:\s+(.*?))??(?:\s+#+)?\s*$/
const RULE = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/
const QUOTE = /^ {0,3}>\s?/
const ITEM = /^( *)([-*+]|\d{1,9}[.)])(?:( {1,4})(?=\S)| {4,}|$)/
const DIVIDER = /^ {0,3}\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/

function cells(line) {
  const out = []
  let cell = '', code = false
  const text = line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '')
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '\\' && text[i + 1] === '|') { cell += '|'; i++; continue }
    if (text[i] === '`') code = !code
    if (text[i] === '|' && !code) { out.push(cell.trim()); cell = '' } else cell += text[i]
  }
  out.push(cell.trim())
  return out
}

const startsTable = (lines, i) => lines[i].includes('|') && i + 1 < lines.length && lines[i + 1].includes('-') && DIVIDER.test(lines[i + 1])
  && (lines[i + 1].includes('|') || lines[i].trim().startsWith('|'))

const startsBlock = (lines, i) => FENCE.test(lines[i]) || HEADING.test(lines[i]) || RULE.test(lines[i]) || QUOTE.test(lines[i])
  || ITEM.test(lines[i]) || startsTable(lines, i)

function blocks(lines, depth) {
  const out = []
  if (depth > DEPTH) return [{ type: 'paragraph', children: [{ type: 'text', text: lines.join('\n') }] }]
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    let match
    if (!line.trim()) { i++; continue }
    if ((match = FENCE.exec(line))) {
      const fence = match[1], indent = line.length - line.trimStart().length, body = []
      for (i++; i < lines.length; i++) {
        const end = lines[i].trim()
        if (end.startsWith(fence) && !end.replaceAll(fence[0], '')) { i++; break }
        body.push(lines[i].replace(new RegExp(`^ {0,${indent}}`), ''))
      }
      out.push({ type: 'code', lang: match[2].trim().split(/\s+/)[0], text: body.join('\n') })
    } else if ((match = HEADING.exec(line))) {
      out.push({ type: 'heading', level: match[1].length, children: parseInline(match[2] ?? '') })
      i++
    } else if (RULE.test(line)) {
      out.push({ type: 'rule' }); i++
    } else if (QUOTE.test(line)) {
      const body = []
      while (i < lines.length && (QUOTE.test(lines[i]) || (lines[i].trim() && body.length && !startsBlock(lines, i)))) {
        body.push(lines[i++].replace(QUOTE, ''))
      }
      out.push({ type: 'quote', children: blocks(body, depth + 1) })
    } else if ((match = ITEM.exec(line))) {
      const base = match[1].length, ordered = /\d/.test(match[2])
      const items = []
      let loose = false, gap = false
      while (i < lines.length) {
        const item = ITEM.exec(lines[i])
        if (!item || item[1].length < base || item[1].length > base + 1 || /\d/.test(item[2]) !== ordered || RULE.test(lines[i])) break
        if (gap) loose = true
        const width = item[1].length + item[2].length + (item[3]?.length ?? 1)
        const body = [lines[i].slice(width)]
        gap = false
        for (i++; i < lines.length; i++) {
          const next = lines[i]
          const indent = next.length - next.trimStart().length
          if (!next.trim()) { gap = true; body.push(''); continue }
          const nested = indent > base + 1 && ITEM.test(next)
          if (indent >= width || nested) {
            if (gap && !nested) loose = true
            gap = false
            body.push(next.slice(Math.min(indent, width)))
          } else if (!gap && !startsBlock(lines, i)) body.push(next.trimStart())
          else break
        }
        items.push(body)
      }
      out.push({ type: 'list', ordered, start: ordered ? parseInt(match[2], 10) : 1, loose, items: items.map(body => blocks(body, depth + 1)) })
    } else if (startsTable(lines, i)) {
      const header = cells(line)
      const align = cells(lines[i + 1]).map(c => c.endsWith(':') ? (c.startsWith(':') ? 'center' : 'right') : null)
      const rows = []
      for (i += 2; i < lines.length && lines[i].trim() && lines[i].includes('|'); i++) rows.push(cells(lines[i]))
      out.push({ type: 'table', align, header: header.map(c => parseInline(c)), rows: rows.map(r => header.map((_, k) => parseInline(r[k] ?? ''))) })
    } else {
      const body = [line.trimStart()]
      let level = 0
      for (i++; i < lines.length && lines[i].trim(); i++) {
        const under = /^ {0,3}(=+|-+)\s*$/.exec(lines[i])
        if (under) { level = under[1][0] === '=' ? 1 : 2; i++; break }
        if (startsBlock(lines, i)) break
        body.push(lines[i].trimStart())
      }
      const children = parseInline(body.join('\n').trimEnd())
      out.push(level ? { type: 'heading', level, children } : { type: 'paragraph', children })
    }
  }
  return out
}

export function parseMarkdown(text) {
  const clean = String(text ?? '').replace(/\r\n?/g, '\n').replace(/\t/g, '    ').replace(/<!--[\s\S]*?-->/g, '')
  return blocks(clean.split('\n'), 0)
}

/** The words of a piece of Markdown, without its marks. */
export function plainText(text) {
  const walk = nodes => nodes.map(n => {
    if (n.type === 'cite') return ''
    if (n.type === 'image') return n.alt
    if (n.type === 'break') return ' '
    if (n.type === 'list') return n.items.map(walk).join(' ')
    if (n.type === 'table') return [n.header, ...n.rows].map(row => row.map(walk).join(', ')).join('. ') + ' '
    const inner = n.text ?? walk(n.children ?? [])
    return ['paragraph', 'heading', 'quote'].includes(n.type) || (n.type === 'code' && n.lang !== undefined) ? inner + ' ' : inner
  }).join('')
  return walk(parseMarkdown(text)).replace(/\s+/g, ' ').replace(/ ([.,;:!?])/g, '$1').trim()
}

/** The same for one line, such as a heading: "2. Setup" stays that, and doesn't become a list. */
export const plainLine = text => plainText(`# ${text ?? ''}`)

// ---------------------------------------------------------------- Markdown: the tree to DOM

/**
 * options: citations (true or the numbers that have a source) turns [1] into buttons, onCite(n),
 * links: false writes links as text, level: the heading level that `#` gets, document.
 */
export function renderMarkdown(text, options = {}) {
  const doc = options.document ?? globalThis.document
  const known = options.citations === true ? null : new Set(options.citations ?? [])
  const make = (tag, attrs = {}, children = []) => {
    const node = doc.createElement(tag)
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value)
    for (const child of children) node.appendChild(child)
    return node
  }
  const say = value => doc.createTextNode(value)

  function inline(node) {
    switch (node.type) {
      case 'text': return say(node.text)
      case 'code': return make('code', {}, [say(node.text)])
      case 'break': return make('br')
      case 'strong': case 'em': case 'del': return make(node.type, {}, node.children.map(inline))
      case 'image': return make('img', { src: node.src, alt: node.alt, loading: 'lazy' })
      case 'cite': {
        if (!options.citations || (known && !known.has(node.n))) return say(`[${node.n}]`)
        const button = make('button', { type: 'button', class: 'cite', 'data-n': String(node.n), 'aria-label': `Source ${node.n}` }, [say(String(node.n))])
        if (options.onCite) button.addEventListener('click', () => options.onCite(node.n))
        return button
      }
      case 'link': {
        if (options.links === false) return make('span', {}, node.children.map(inline))
        const attrs = node.external ? { href: node.href, target: '_blank', rel: 'noopener noreferrer' } : { href: node.href }
        return make('a', attrs, node.children.map(inline))
      }
      default: return say('')
    }
  }

  function block(node, tight) {
    switch (node.type) {
      case 'paragraph': return tight ? null : make('p', {}, node.children.map(inline))
      case 'heading': return make(`h${Math.min(6, node.level - 1 + (options.level ?? 3))}`, {}, node.children.map(inline))
      case 'rule': return make('hr')
      case 'quote': return make('blockquote', {}, list(node.children))
      case 'code': return make('pre', { tabindex: '0' }, [make('code', {}, [say(node.text)])])
      case 'list': {
        const attrs = node.ordered && node.start !== 1 ? { start: String(node.start) } : {}
        return make(node.ordered ? 'ol' : 'ul', attrs, node.items.map(item => make('li', {}, list(item, !node.loose))))
      }
      case 'table': {
        const row = (tag, values) => make('tr', {}, values.map((value, k) =>
          make(tag, node.align[k] ? { class: node.align[k] } : {}, value.map(inline))))
        const table = make('table', {}, [make('thead', {}, [row('th', node.header)]), make('tbody', {}, node.rows.map(r => row('td', r)))])
        return make('div', { class: 'md-table', tabindex: '0', role: 'region', 'aria-label': 'Table' }, [table])
      }
      default: return null
    }
  }

  function list(nodes, tight = false) {
    return nodes.flatMap(node => tight && node.type === 'paragraph' ? node.children.map(inline) : [block(node)]).filter(Boolean)
  }

  const fragment = doc.createDocumentFragment()
  for (const node of list(parseMarkdown(text))) fragment.appendChild(node)
  return fragment
}

// ---------------------------------------------------------------- shared: elements and styles

/** h('button', {class: 'x', onclick}, 'text', child). Strings become text nodes. */
export function h(tag, props = {}, ...children) {
  const node = document.createElement(tag)
  for (const [name, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue
    if (name.startsWith('on')) node.addEventListener(name.slice(2), value)
    else node.setAttribute(name, value === true ? '' : value)
  }
  node.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false))
  return node
}

export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag)
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value)
  node.append(...children.flat().filter(Boolean))
  return node
}

const ICONS = {
  close: ['M6 6l12 12M18 6L6 18'],
  more: ['M5 12h.01M12 12h.01M19 12h.01'],
  compose: ['M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6', 'M17.5 3.5a2.1 2.1 0 0 1 3 3L12 15l-4 1 1-4z'],
  send: ['M12 19V5M6 11l6-6 6 6'],
  up: ['M7 11v9H4v-9z', 'M7 11l4-7c1.5 0 2.500 1 2.500 2.500V9h4.800a2 2 0 0 1 2 2.300l-1.100 7a2 2 0 0 1-2 1.700H7'],
  down: ['M17 13V4h3v9z', 'M17 13l-4 7c-1.500 0-2.500-1-2.500-2.500V15H5.700a2 2 0 0 1-2-2.300l1.100-7a2 2 0 0 1 2-1.700H17'],
  chevron: ['M9 6l6 6-6 6'],
  search: ['M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4'],
  copy: ['M9 9h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1z', 'M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1'],
  check: ['M5 12.500l4.500 4.500L19 7'],
  page: ['M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z', 'M14 3v5h5'],
}

export function icon(name) {
  return svg('svg', { class: `icon i-${name}`, viewBox: '0 0 24 24', 'aria-hidden': 'true', focusable: 'false' },
    ICONS[name].map(d => svg('path', { d })))
}

const sheets = new Map()

export function adopt(root, ...css) {
  root.adoptedStyleSheets = css.map(text => {
    if (!sheets.has(text)) {
      const sheet = new CSSStyleSheet()
      sheet.replaceSync(text)
      sheets.set(text, sheet)
    }
    return sheets.get(text)
  })
}

const LIGHT = `color-scheme: light; --bg:#fff; --bg2:#f5f6f8; --text:#16181d; --soft:#565d69; --line:#e1e4e9; --control:#868d98;
  --wash:#eef0fd; --good:#11692b; --good-bg:#e8f6ec; --warn:#6b4800; --warn-bg:#fff4d9; --warn-line:#edd393; --bad:#a3231c; --bad-bg:#fdecea;
  --accent:var(--accent-l, #4a4fd6); --on-accent:var(--on-accent-l, #fff); --link:var(--link-l, #3a40c2);
  --c1:#4a4fd6; --c2:#c98300; --c3:#9aa1ad; --c4:#0d8f76; --shadow:0 18px 50px rgba(16,20,40,.18), 0 3px 12px rgba(16,20,40,.10);`
const DARK = `color-scheme: dark; --bg:#181a20; --bg2:#21242c; --text:#eceef3; --soft:#a9b1be; --line:#313641; --control:#727a88;
  --wash:#262a4a; --good:#6fd48a; --good-bg:#17301f; --warn:#f4c25c; --warn-bg:#32290f; --warn-line:#5c4a1a; --bad:#ff9a93; --bad-bg:#3a1d1c;
  --accent:var(--accent-d, #8d92ff); --on-accent:var(--on-accent-d, #0e1020); --link:var(--link-d, #aeb3ff);
  --c1:#8d92ff; --c2:#e0a030; --c3:#6b7280; --c4:#2cb89b; --shadow:0 18px 50px rgba(0,0,0,.55), 0 0 0 1px rgba(255,255,255,.05);`

export const BASE_CSS = `
:host { ${LIGHT} }
@media (prefers-color-scheme: dark) { :host { ${DARK} } }
:host([theme="light"]) { ${LIGHT} }
:host([theme="dark"]) { ${DARK} }
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
.root { font: 400 15px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: var(--text); letter-spacing: normal; text-transform: none;
  text-align: left; white-space: normal; word-spacing: normal; overflow-wrap: break-word; -webkit-font-smoothing: antialiased; }
h1, h2, h3, h4, h5, h6, p, ul, ol, figure, blockquote { margin: 0; }
a { color: var(--link); text-underline-offset: 2px; }
button, input, textarea, select { font: inherit; color: inherit; letter-spacing: inherit; margin: 0; }
button { cursor: pointer; }
button:disabled { cursor: default; opacity: .5; }
:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
.icon { width: 18px; height: 18px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.icon.i-more { stroke-width: 2.8; }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 7px; min-height: 36px; padding: 6px 14px; border-radius: 9px;
  border: 1px solid var(--control); background: var(--bg); font-weight: 560; font-size: 14px; text-decoration: none; }
.btn:hover:not(:disabled) { background: var(--bg2); }
.btn.primary { background: var(--accent); border-color: var(--accent); color: var(--on-accent); }
.btn.primary:hover:not(:disabled) { background: var(--accent); filter: brightness(1.08); }
.iconbtn { display: inline-grid; place-items: center; width: 34px; height: 34px; padding: 0; border: 0; border-radius: 8px; background: none; color: var(--soft); }
.iconbtn:hover:not(:disabled) { background: var(--bg2); color: var(--text); }
`

export const MARKDOWN_CSS = `
.md > * + * { margin-top: .7em; }
.md h3, .md h4, .md h5, .md h6 { font-size: 1em; line-height: 1.35; margin-top: 1.1em; }
.md ul, .md ol { padding-left: 1.4em; }
.md li + li { margin-top: .25em; }
.md li > ul, .md li > ol, .md li > p + p { margin-top: .25em; }
.md li::marker { color: var(--soft); }
.md code { font: .86em/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; background: var(--bg2); border: 1px solid var(--line);
  border-radius: 5px; padding: .08em .32em; overflow-wrap: anywhere; }
.md pre { background: var(--bg2); border: 1px solid var(--line); border-radius: 9px; padding: 10px 12px; overflow-x: auto; }
.md pre code { background: none; border: 0; padding: 0; white-space: pre; overflow-wrap: normal; }
.md blockquote { border-left: 3px solid var(--line); padding-left: 12px; color: var(--soft); }
.md blockquote > * + * { margin-top: .5em; }
.md hr { border: 0; border-top: 1px solid var(--line); }
.md img { max-width: 100%; height: auto; border-radius: 8px; border: 1px solid var(--line); }
.md-table { overflow-x: auto; max-width: 100%; border: 1px solid var(--line); border-radius: 9px; }
.md table { border-collapse: collapse; width: 100%; font-size: .93em; }
.md th, .md td { text-align: left; vertical-align: top; padding: 7px 11px; border-bottom: 1px solid var(--line); min-width: 5.5em; overflow-wrap: normal; }
.md th { background: var(--bg2); font-weight: 620; }
.md tbody tr:last-child td { border-bottom: 0; }
.md .center { text-align: center; }
.md .right { text-align: right; }
.cite { display: inline-block; min-width: 18px; height: 18px; margin: 0 1px; padding: 0 5px; vertical-align: .12em; border: 0; border-radius: 6px;
  background: var(--wash); color: var(--link); font-size: 11px; font-weight: 700; line-height: 18px; }
.cite:hover { background: var(--accent); color: var(--on-accent); }
`

export const SOURCES_CSS = `
.sources { display: grid; gap: 6px; list-style: none; padding: 0; margin: 0; }
.source { border: 1px solid var(--line); border-radius: 10px; background: var(--bg); overflow: hidden; }
.source > button { display: flex; align-items: center; gap: 8px; width: 100%; padding: 8px 10px; border: 0; background: none; text-align: left; font-size: 13px; line-height: 1.4; }
.source > button:hover { background: var(--bg2); }
.source > button:focus-visible { outline-offset: -3px; }
.source .num { flex: none; min-width: 20px; height: 20px; padding: 0 5px; border-radius: 6px; background: var(--wash); color: var(--link); font-size: 11px; font-weight: 700; line-height: 20px; text-align: center; }
.source .num .icon { width: 13px; height: 13px; vertical-align: -2px; }
.source .where { flex: 1; min-width: 0; font-weight: 560; }
.source .where small { font-size: inherit; font-weight: 400; color: var(--soft); }
.source > button > .icon { width: 15px; height: 15px; color: var(--soft); transition: transform .15s; }
.source > button[aria-expanded="true"] > .icon { transform: rotate(90deg); }
.source .body { border-top: 1px solid var(--line); padding: 10px 12px 12px; font-size: 13.5px; }
.source .open { display: inline-block; margin-top: 10px; font-weight: 600; font-size: 13px; }
.source.flash { animation: flash 1.4s ease-out; }
@keyframes flash { 0%, 35% { border-color: var(--accent); box-shadow: 0 0 0 3px var(--wash); background: var(--wash); } }
@media (prefers-reduced-motion: reduce) { .source.flash { animation: none; border-color: var(--accent); box-shadow: 0 0 0 3px var(--wash); } .source > button > .icon { transition: none; } }
`

let serial = 0
export const newId = prefix => `${prefix}-${++serial}`

/** The path of a source: "Article › Heading", without saying the same thing twice. */
export function crumbs(source) {
  const trail = source.breadcrumb?.length ? [source.breadcrumb[0], source.breadcrumb.at(-1)] : [source.article, source.heading]
  return trail.filter((part, k) => part && part !== trail[k - 1])
}

/** A source card: its number, where it's from, and on request the section itself and a link to the page. */
export function sourceCard(source) {
  const id = newId('source')
  const [article, ...rest] = crumbs(source)
  const link = safeUrl(source.url)
  const body = h('div', { class: 'body', id, hidden: true })
  const toggle = h('button', { type: 'button', 'aria-expanded': 'false', 'aria-controls': id },
    h('span', { class: 'num' }, source.n ? String(source.n) : icon('page')),
    h('span', { class: 'where' }, article ?? 'Page', rest.length ? h('small', {}, ` › ${rest.join(' › ')}`) : null),
    icon('chevron'))
  const card = h('li', { class: 'source', 'data-n': source.n }, toggle, body)
  toggle.addEventListener('click', () => {
    const open = body.hidden
    if (open && !body.hasChildNodes()) {
      const text = h('div', { class: 'md' })
      text.append(renderMarkdown(source.markdown ?? '', { level: 4 }))
      body.append(text)
      if (link) body.append(h('a', { class: 'open', href: link.href, target: link.external && '_blank', rel: link.external && 'noopener noreferrer' }, 'Open the page'))
    }
    body.hidden = !open
    toggle.setAttribute('aria-expanded', String(open))
  })
  return card
}

export const sourceList = (sources, label = 'Sources') => h('ul', { class: 'sources', 'aria-label': label }, sources.map(sourceCard))

/** Scrolls to the card with this number inside `within`, and flashes it. */
export function showSource(within, n) {
  const card = within.querySelector(`.source[data-n="${Number(n)}"]`)
  if (!card) return
  card.classList.remove('flash')
  void card.offsetWidth
  card.classList.add('flash')
  card.scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  card.querySelector('button').focus({ preventScroll: true })
}

// ---------------------------------------------------------------- shared: the accent colour

const channel = v => (v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
const luminance = ([r, g, b]) => 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
const contrast = (a, b) => (Math.max(luminance(a), luminance(b)) + 0.05) / (Math.min(luminance(a), luminance(b)) + 0.05)
const hex = rgb => '#' + rgb.map(v => Math.round(v).toString(16).padStart(2, '0')).join('')

/** An app's own colour, with text on it, and as text, that stay readable (WCAG AA) in light and dark. */
export function applyAccent(host, value) {
  const names = ['--accent-l', '--accent-d', '--on-accent-l', '--on-accent-d', '--link-l', '--link-d']
  for (const name of names) host.style.removeProperty(name)
  if (!value || !CSS.supports('color', value)) return
  const context = document.createElement('canvas').getContext('2d')
  context.fillStyle = value
  context.fillRect(0, 0, 1, 1)
  const rgb = [...context.getImageData(0, 0, 1, 1).data].slice(0, 3)
  const on = hex(contrast(rgb, [255, 255, 255]) >= contrast(rgb, [14, 16, 32]) ? [255, 255, 255] : [14, 16, 32])
  const readable = (background, toward) => {
    let mix = rgb
    for (let t = 0; t <= 1 && contrast(mix, background) < 5; t += 0.05) mix = rgb.map((v, k) => v + (toward[k] - v) * t)
    return hex(mix)
  }
  const values = [hex(rgb), hex(rgb), on, on, readable([245, 246, 248], [0, 0, 0]), readable([38, 42, 74], [255, 255, 255])]
  names.forEach((name, k) => host.style.setProperty(name, values[k]))
}

// ---------------------------------------------------------------- shared: the requests

export class HelpError extends Error {
  constructor(message, { kind = 'server', status = 0, id = null } = {}) {
    super(message)
    Object.assign(this, { kind, status, id })
  }
}

export async function request(base, path, { method = 'GET', body, signal, timeout = 30000 } = {}) {
  const limit = AbortSignal.timeout(timeout)
  let response, data
  try {
    response = await fetch(base + path, {
      method, credentials: 'same-origin', signal: signal ? AbortSignal.any([signal, limit]) : limit,
      headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined,
    })
    data = await response.json().catch(() => null)
  } catch (error) {
    if (signal?.aborted) throw error
    if (limit.aborted) throw new HelpError('This is taking longer than usual.', { kind: 'timeout' })
    throw new HelpError("Can't reach the server. Check your connection and try again.", { kind: 'network' })
  }
  if (response.ok && data) return data
  const status = response.status
  if (status === 429) throw new HelpError("That's a lot of questions in a short time. Please wait a while and try again.", { kind: 'limit', status })
  if (status === 401 || status === 403) throw new HelpError("You don't have access to this. Try signing in again.", { kind: 'access', status })
  if (status === 404) throw new HelpError("That couldn't be found.", { kind: 'missing', status })
  throw new HelpError('Something went wrong on our side. Please try again.', { status })
}

export function randomId() {
  return crypto.randomUUID?.() ?? [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('')
}

/** Asks (or, with `id`, goes on waiting for) a question, for at most a minute. */
export async function ask(base, { body, id, signal, onId, patience = 60000 }) {
  const until = Date.now() + patience
  const left = () => Math.max(1, Math.ceil((until - Date.now()) / 1000))
  const late = () => new HelpError('This is taking longer than usual.', { kind: 'timeout', id })
  let question = null
  if (!id) {
    question = await request(base, '/questions?wait=25', { method: 'POST', body, signal, timeout: 35000 })
    id = question.id
    onId?.(id)
  }
  while (!question || question.status === 'working') {
    if (Date.now() >= until) throw late()
    const wait = Math.min(25, left())
    const before = Date.now()
    try {
      question = await request(base, `/questions/${encodeURIComponent(id)}?wait=${wait}`, { signal, timeout: (wait + 3) * 1000 })
    } catch (error) {
      if (error.kind === 'network' || error.kind === 'timeout') error.id = id
      throw error
    }
    // A server that answers at once while still working mustn't be asked in a tight loop.
    if (question.status === 'working' && Date.now() - before < 1000) await new Promise(done => setTimeout(done, 1200))
  }
  return question
}
