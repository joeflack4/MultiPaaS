// The help pages' Markdown: node --test tests/test_help_pages.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { parseInline, parseMarkdown, plainText, renderMarkdown, safeUrl } from '../agent_service/help/static/markdown.js'

// Just enough of a DOM to see which elements, attributes and text are made.
class Node {
  constructor(tag, text) { Object.assign(this, { tag, text, attrs: {}, children: [], listeners: {} }) }
  setAttribute(name, value) { this.attrs[name] = String(value) }
  appendChild(child) { this.children.push(child); return child }
  addEventListener(type, listener) { this.listeners[type] = listener }
}
const document = {
  createElement: tag => new Node(tag),
  createTextNode: text => new Node('#text', String(text)),
  createDocumentFragment: () => new Node('#fragment'),
}
const render = (text, options) => renderMarkdown(text, { document, ...options })
const all = (node, tag) => [...(node.tag === tag ? [node] : []), ...node.children.flatMap(c => all(c, tag))]
const textOf = node => node.tag === '#text' ? node.text : node.children.map(textOf).join('')
const elements = node => [...(node.tag.startsWith('#') ? [] : [node]), ...node.children.flatMap(elements)]

test('headings, paragraphs and rules', () => {
  const tree = parseMarkdown('# One\n\nTwo\nlines.\n\n## Three ##\n\n---\n')
  assert.deepEqual(tree.map(n => n.type), ['heading', 'paragraph', 'heading', 'rule'])
  assert.equal(tree[1].children[0].text, 'Two lines.')
  assert.equal(tree[2].level, 2)
  assert.equal(tree[2].children[0].text, 'Three')
})

test('nested and numbered lists', () => {
  const [list] = parseMarkdown('1. First\n   - inside\n     - deeper\n2. Second\n\n       kept with it')
  assert.equal(list.ordered, true)
  assert.equal(list.items.length, 2)
  assert.equal(list.items[0][1].type, 'list')
  assert.equal(list.items[0][1].items[0][1].type, 'list')
  const html = render('- a\n  - b\n- c')
  assert.equal(all(html, 'ul').length, 2)
  assert.equal(all(html, 'li').length, 3)
  assert.equal(all(html, 'p').length, 0, 'a tight list has no paragraphs')
})

test('tables sit in a box that scrolls', () => {
  const html = render('| Seed | Days |\n|:--|--:|\n| Wheat \\| rye | 3 |\n| Corn |')
  const [box] = all(html, 'div')
  assert.equal(box.attrs.class, 'md-table')
  assert.deepEqual(all(html, 'th').map(textOf), ['Seed', 'Days'])
  assert.deepEqual(all(html, 'td').map(textOf), ['Wheat | rye', '3', 'Corn', ''])
  assert.equal(all(html, 'td')[1].attrs.class, 'right')
})

test('code, quotes, bold and italics', () => {
  const html = render('> **Bold**, *italic*, _also_ and `a*b*c`.\n\n```js\n<b>not bold</b>\n```\n\nsnake_case_name, 2 * 3 * 4')
  assert.equal(all(html, 'blockquote').length, 1)
  assert.deepEqual(all(html, 'strong').map(textOf), ['Bold'])
  assert.deepEqual(all(html, 'em').map(textOf), ['italic', 'also'])
  assert.deepEqual(all(html, 'code').map(textOf), ['a*b*c', '<b>not bold</b>'])
  assert.match(textOf(html), /snake_case_name, 2 \* 3 \* 4/)
  assert.deepEqual(parseInline('***both***')[0].children[0].type, 'em')
})

test('links: the app’s own in place, others in a new tab', () => {
  const links = all(render('[a](/Farming#sowing) [b](#sowing) [c](https://example.com/x_(y)) [d](mailto:help@example.com) <https://example.org>'), 'a')
  assert.deepEqual(links.map(a => a.attrs.href),
    ['/Farming#sowing', '#sowing', 'https://example.com/x_(y)', 'mailto:help@example.com', 'https://example.org'])
  assert.deepEqual(links.map(a => a.attrs.target), [undefined, undefined, '_blank', undefined, '_blank'])
  assert.equal(links[2].attrs.rel, 'noopener noreferrer')
  assert.equal(all(render('[a](/x)', { links: false }), 'a').length, 0)
})

test('hostile links and images are only text', () => {
  const bad = ['javascript:alert(1)', 'JavaScript:alert(1)', 'java\tscript:alert(1)', 'data:text/html,<script>1</script>', 'vbscript:x',
    '//evil.example', '/\\evil.example', 'https:evil', 'javascript&#58;alert(1)', 'relative/page']
  for (const address of bad) {
    assert.equal(safeUrl(address), null, address)
    const html = render(`[x](${address}) ![y](${address}) <${address}>`)
    assert.equal(all(html, 'a').length + all(html, 'img').length, 0, address)
  }
  assert.equal(safeUrl('mailto:a@b.c', { image: true }), null)
  assert.match(textOf(render('[x](javascript:alert(1))')), /^x/)
})

test('HTML in a document is shown as text, never made', () => {
  const hostile = '<img src=x onerror=alert(1)>\n\n<script>alert(1)</script> [<svg onload=x>](/ok) ![" onerror="x](/a.png)'
  const html = render(hostile)
  assert.deepEqual([...new Set(elements(html).map(n => n.tag))].sort(), ['a', 'img', 'p'])
  const [image] = all(html, 'img')
  assert.deepEqual(Object.keys(image.attrs).sort(), ['alt', 'loading', 'src'])
  assert.equal(image.attrs.alt, '" onerror="x')
  assert.match(textOf(html), /<img src=x onerror=alert\(1\)>/)
})

test('citations become buttons only when asked, and only for sources there are', () => {
  assert.equal(all(render('Yes [1].'), 'button').length, 0)
  const asked = []
  const html = render('Yes [1][2], not [9]. `[1]` [1](/x)', { citations: [1, 2], onCite: n => asked.push(n) })
  const buttons = all(html, 'button')
  assert.deepEqual(buttons.map(textOf), ['1', '2'])
  assert.equal(buttons[0].attrs['aria-label'], 'Source 1')
  buttons[1].listeners.click()
  assert.deepEqual(asked, [2])
  assert.match(textOf(html), /not \[9\]/)
})

test('plain words, for a screen reader', () => {
  assert.equal(plainText('## Title\n\nUse **the** [bench](/x) [1].\n\n- one\n- two'), 'Title Use the bench. one two')
})

test('very deep or long input neither hangs nor throws', () => {
  const start = Date.now()
  for (const text of ['['.repeat(50000), '>'.repeat(5000), '*a'.repeat(20000), '`'.repeat(20001), '- '.repeat(5000), '![('.repeat(10000)]) render(text)
  assert.ok(Date.now() - start < 5000)
})

test('no page text is ever put in as HTML', () => {
  for (const file of ['markdown.js', 'widget.js', 'desk.js', 'pages.js']) {
    const code = readFileSync(new URL(`../agent_service/help/static/${file}`, import.meta.url), 'utf8')
    assert.doesNotMatch(code, /innerHTML\s*=|outerHTML\s*=|insertAdjacentHTML|document\.write|\beval\(|style="/, file)
  }
})
