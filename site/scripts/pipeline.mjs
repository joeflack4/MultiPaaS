/** Turns the repo's Markdown into the site's pages, as pages.mjs says. It reads and returns text: content.mjs writes the files. */
import { posix } from 'node:path'
import GithubSlugger from 'github-slugger'
import { toString } from 'mdast-util-to-string'
import remarkFrontmatter from 'remark-frontmatter'
import remarkGfm from 'remark-gfm'
import remarkParse from 'remark-parse'
import remarkStringify from 'remark-stringify'
import { unified } from 'unified'

const markdown = unified()
  .use(remarkParse)
  .use(remarkFrontmatter)
  .use(remarkGfm)
  .use(remarkStringify, { bullet: '-', rule: '-', resourceLink: true })

export const parse = (text) => markdown.parse(text)
const write = (root) => markdown.stringify(root)
const html = (value) => ({ type: 'html', value })

/** Plain text of a node. Straight and curly apostrophes count as the same when names are compared. */
const plain = (node) => toString(node).replaceAll('\n', ' ').trim()
const same = (text) => text.replaceAll('’', "'")

/** Every node with its parent, parents first. */
export function* walk(node, parent) {
  yield [node, parent]
  for (const child of [...(node.children ?? [])]) yield* walk(child, node)
}

/** A source file: its text, its headings with their anchors, and its ## sections. */
function readSource(path, text) {
  const slugger = new GithubSlugger()
  const tree = parse(text)
  const headings = tree.children
    .filter((node) => node.type === 'heading')
    .map((node) => ({ depth: node.depth, text: plain(node), anchor: slugger.slug(toString(node)), at: node.position.start.offset }))
  const tops = headings.filter((h) => h.depth <= 2)
  const sections = tops.filter((h) => h.depth === 2).map((h) => ({ ...h, end: tops.find((t) => t.at > h.at)?.at ?? text.length }))
  const h1 = tree.children.find((node) => node.type === 'heading' && node.depth === 1)
  const start = h1 ? h1.position.end.offset : (tree.children.find((n) => n.type === 'yaml')?.position.end.offset ?? 0)
  return { path, text, headings, sections, start }
}

/** The parts of the source that an entry takes, as [from, to] offsets. */
function ranges(entry, source) {
  if (!entry.intro && !entry.sections) return [[source.start, source.text.length]]
  const intro = entry.intro ? [[source.start, source.sections[0]?.at ?? source.text.length]] : []
  const taken = (entry.sections ?? []).map((name) => {
    const found = source.sections.find((s) => same(s.text) === same(name))
    if (!found) throw new Error(`${entry.slug}: ${source.path} has no "## ${name}"`)
    return [found.at, found.end]
  })
  return [...intro, ...taken]
}

/** Takes, replaces, leaves out and reshapes. Links are rewritten later, when every page's anchors are known. */
function shape(entry, source) {
  const fail = (what) => {
    throw new Error(`${entry.slug}: ${what} (${source.path})`)
  }
  const parts = ranges(entry, source)
  let text = parts.map(([from, to]) => source.text.slice(from, to).trim()).join('\n\n')
  for (const [from, to] of entry.replace ?? []) {
    if (!text.includes(from)) fail(`the text to replace wasn't found: ${JSON.stringify(from)}`)
    text = text.replaceAll(from, () => to)
  }
  const tree = parse(text)

  // The source's headings that were taken, in the same order as the headings of the page
  const originals = parts.flatMap(([from, to]) => source.headings.filter((h) => h.at >= from && h.at < to))
  const headings = tree.children.filter((node) => node.type === 'heading')
  if (headings.length !== originals.length) fail('a replacement added or removed a heading')
  headings.forEach((node, i) => (node.data = { original: originals[i] }))

  // Leave out
  for (const what of entry.leaveOut ?? []) {
    const heading = /^(#+) (.*)$/.exec(what)
    if (heading) {
      const from = tree.children.findIndex((n) => n.type === 'heading' && n.depth === heading[1].length && same(plain(n)) === same(heading[2]))
      if (from < 0) fail(`there is no heading to leave out: "${what}"`)
      tree.children.splice(from, sectionEnd(tree, from) - from)
    } else {
      const found = findBlock(tree, what, ['paragraph', 'listItem', 'code', 'table', 'blockquote'])
      if (!found) fail(`nothing to leave out starts with "${what}"`)
      const [node, parent] = found
      parent.children.splice(parent.children.indexOf(node), 1)
    }
  }
  dropEmptyLists(tree)

  // One section on its own: its heading is the page's title
  const titled = !entry.intro && entry.sections?.length === 1 && tree.children[0]?.type === 'heading'
  const titleAnchor = titled ? tree.children.shift().data.original.anchor : null
  if (titled) for (const [node] of walk(tree)) if (node.type === 'heading') node.depth -= 1

  for (const [starts, title] of Object.entries(entry.codeTitles ?? {})) {
    const code = [...walk(tree)].map(([n]) => n).find((n) => n.type === 'code' && n.value.startsWith(starts))
    if (!code) fail(`no code block starts with ${JSON.stringify(starts)}`)
    code.meta = [code.meta, `title="${title}"`].filter(Boolean).join(' ')
    code.lang ??= 'txt'
  }

  for (const aside of entry.asides ?? []) addAside(tree, aside, fail)

  // Anchors, before sections are folded away
  const slugger = new GithubSlugger()
  const anchors = new Map()
  if (titleAnchor !== null) anchors.set(titleAnchor, '')
  for (const node of tree.children.filter((n) => n.type === 'heading'))
    anchors.set(node.data.original.anchor, slugger.slug(toString(node)))

  for (const name of entry.details ?? []) {
    const from = tree.children.findIndex((n) => n.type === 'heading' && same(plain(n)) === same(name))
    if (from < 0) fail(`there is no heading to fold away: "${name}"`)
    const heading = tree.children[from]
    const to = sectionEnd(tree, from)
    const id = anchors.get(heading.data.original.anchor)
    tree.children.splice(to, 0, html('</details>'))
    tree.children.splice(from, 1, html(`<details>\n<summary id="${id}">${escapeHtml(plain(heading))}</summary>`))
  }

  if (entry.prepend) tree.children.unshift(...parse(entry.prepend).children)
  return { entry, source, tree, anchors }
}

const escapeHtml = (text) => text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;')

/** Where the section that starts at `from` ends: at the next heading that isn't below it. */
function sectionEnd(tree, from) {
  const { depth } = tree.children[from]
  const next = tree.children.findIndex((n, i) => i > from && n.type === 'heading' && n.depth <= depth)
  return next < 0 ? tree.children.length : next
}

function findBlock(tree, starts, types) {
  for (const [node, parent] of walk(tree)) if (types.includes(node.type) && same(plain(node)).startsWith(same(starts))) return [node, parent]
}

function dropEmptyLists(tree) {
  for (const [node, parent] of [...walk(tree)].reverse())
    if (['list', 'listItem', 'blockquote'].includes(node.type) && !node.children.length) parent.children.splice(parent.children.indexOf(node), 1)
}

/** Turns a paragraph or a list item into a callout. A list is split around its item. */
function addAside(tree, { starts, type, title }, fail) {
  if (!['note', 'tip', 'caution', 'danger'].includes(type)) fail(`there is no callout named ${type}`)
  const found = findBlock(tree, starts, ['listItem', 'paragraph'])
  if (!found) fail(`no paragraph or list item starts with "${starts}"`)
  const [node, parent] = found
  const open = html(`:::${type}${title ? `[${title}]` : ''}`)
  const at = parent.children.indexOf(node)
  if (node.type === 'paragraph') {
    // The only paragraph of a list item: the item is what becomes the callout
    if (parent.type === 'listItem' && parent.children.length === 1) return addAsideForItem(tree, parent, open)
    parent.children.splice(at, 1, open, node, html(':::'))
  } else addAsideForItem(tree, node, open)
}

function addAsideForItem(tree, item, open) {
  const [, list] = [...walk(tree)].find(([node]) => node === item)
  const [, holder] = [...walk(tree)].find(([node]) => node === list)
  const at = list.children.indexOf(item)
  const rest = (children, offset) => ({ ...list, children, start: list.ordered ? (list.start ?? 1) + offset : null })
  const before = list.children.slice(0, at)
  const after = list.children.slice(at + 1)
  holder.children.splice(holder.children.indexOf(list), 1, ...[
    before.length && rest(before, 0), open, ...item.children, html(':::'), after.length && rest(after, at + 1),
  ].filter(Boolean))
}

const external = /^([a-z][a-z0-9+.-]*:|\/)/i

/** Rewrites the links and images of one page. */
function relink(page, { bySource, sources, images, links }, out) {
  const { entry, source, tree } = page
  const definitions = new Map([...walk(tree)].filter(([n]) => n.type === 'definition').map(([n]) => [n.identifier, n]))

  /** The new address, or null when the link has to become plain text. */
  const target = (url) => {
    if (external.test(url)) return url
    const [path, anchor = ''] = url.split('#')
    const file = path ? posix.normalize(posix.join(posix.dirname(source.path), decodeURI(path))) : source.path
    if (file in links) return links[file]
    const published = bySource.get(file)
    if (!published) return null
    if (!anchor) return `/${published[0].entry.slug}/`
    const wanted = decodeURIComponent(anchor)
    // This page first, so that a section that is on two pages links to itself
    const found = [page, ...published].find((p) => p.source.path === file && p.anchors.has(wanted))
    if (!found) {
      const heading = sources.get(file).headings.find((h) => h.anchor === wanted)
      if (!heading) throw new Error(`${entry.slug}: ${source.path} links to ${url}, and there is no such heading`)
      return null // The heading is in a part that isn't published
    }
    const slug = found.anchors.get(wanted)
    if (found === page) return slug ? `#${slug}` : `/${entry.slug}/`
    return `/${found.entry.slug}/${slug ? `#${slug}` : ''}`
  }

  for (const [node, parent] of walk(tree)) {
    const at = () => parent.children.indexOf(node)
    if (node.type === 'linkReference' || node.type === 'imageReference') {
      const to = definitions.get(node.identifier)
      Object.assign(node, { type: node.type.replace('Reference', ''), url: to.url, title: to.title })
    }
    if (node.type === 'link') {
      const url = target(node.url)
      if (url !== null) node.url = url
      else {
        out.unlinked.push(`${entry.slug}: ${node.url}`)
        parent.children.splice(at(), 1, ...node.children)
      }
    } else if (node.type === 'image' && !/^https?:/i.test(node.url)) {
      const file = posix.normalize(posix.join(posix.dirname(source.path), node.url))
      if (images.includes(file)) {
        out.images.add(file)
        node.url = posix.relative(posix.dirname(`src/content/docs/${pagePath(entry, out.slugs)}`), `src/assets/generated/${file}`)
      } else {
        out.unlinked.push(`${entry.slug}: image ${node.url}`)
        parent.children.splice(at(), 1)
      }
    } else if (node.type === 'image') {
      parent.children.splice(at(), 1) // No images from other sites
      out.unlinked.push(`${entry.slug}: image ${node.url}`)
    } else if (node.type === 'definition') parent.children.splice(at(), 1)
    else if (node.type === 'html' && /\b(href|src)\s*=/i.test(node.value))
      throw new Error(`${entry.slug}: ${source.path} has HTML with a link or an image, which isn't rewritten. Leave it out or replace it`)
  }
}

/** A page that has pages under it is that folder's index. */
const pagePath = (entry, slugs) => (slugs.some((s) => s.startsWith(`${entry.slug}/`)) || !entry.slug.includes('/') ? `${entry.slug}/index.md` : `${entry.slug}.md`)

/**
 * `read(path)` returns a source file's text. Returns { files: Map of path (under src/content/docs) to text,
 * images: the images to copy, unlinked: the links that became plain text }.
 */
export function buildPages(entries, read, { images = [], links = {} } = {}) {
  const slugs = entries.map((e) => e.slug)
  const sources = new Map()
  const bySource = new Map()
  const pages = entries.map((entry) => {
    if (!/^(docs|node|python)(\/[a-z0-9-]+)*$/.test(entry.slug)) throw new Error(`Wrong slug: ${entry.slug}`)
    if (slugs.filter((s) => s === entry.slug).length > 1) throw new Error(`Two pages have the slug ${entry.slug}`)
    if (!sources.has(entry.source)) sources.set(entry.source, readSource(entry.source, read(entry.source)))
    const page = shape(entry, sources.get(entry.source))
    bySource.set(entry.source, [...(bySource.get(entry.source) ?? []), page])
    return page
  })
  const out = { files: new Map(), images: new Set(), unlinked: [], slugs }
  for (const page of pages) {
    relink(page, { bySource, sources, images, links }, out)
    const { title, description, slug } = page.entry
    const front = Object.entries({ title, description, editUrl: false }).map(([k, v]) => `${k}: ${JSON.stringify(v)}`)
    out.files.set(pagePath(page.entry, slugs), `---\n${front.join('\n')}\n---\n\n${write(page.tree)}`)
  }
  return out
}
