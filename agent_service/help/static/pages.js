// <multipaas-help-pages>: the documentation itself: contents, search, and an article with its sections.
// Attributes: base (default /api/help), theme, accent, article (a slug), anchor.
// Links are left to work as they are: the app changes the attributes when its address changes.
import { adopt, applyAccent, BASE_CSS, crumbs, h, icon, MARKDOWN_CSS, newId, plainLine, plainText, renderMarkdown, request, safeUrl } from './markdown.js'

const CSS_TEXT = `
:host { display: block; }
.root { container-type: inline-size; }
.layout { display: grid; grid-template-columns: minmax(0, 1fr); gap: 20px; align-items: start; }
.search { position: relative; }
.search .icon { position: absolute; left: 11px; top: 11px; color: var(--soft); pointer-events: none; }
.search input { width: 100%; height: 40px; padding: 6px 12px 6px 38px; border: 1px solid var(--control); border-radius: 10px; background: var(--bg); }
.search input::placeholder { color: var(--soft); }
.toggle { width: 100%; justify-content: space-between; margin-top: 10px; }
.toggle .icon { transition: transform .15s; }
.toggle[aria-expanded="true"] .icon { transform: rotate(90deg); }
nav.contents { display: none; margin-top: 14px; }
nav.contents.shown { display: block; }
nav.contents ul { list-style: none; margin: 0; padding: 0; }
nav.contents ul ul { margin-left: 11px; padding-left: 8px; border-left: 1px solid var(--line); }
nav.contents a { display: block; padding: 5px 10px; border-radius: 8px; color: var(--text); text-decoration: none; font-size: 14px; line-height: 1.4; }
nav.contents a:hover { background: var(--bg2); }
nav.contents a[aria-current="page"] { background: var(--wash); color: var(--link); font-weight: 620; }
@container (min-width: 720px) {
  .layout { grid-template-columns: 232px minmax(0, 1fr); gap: 40px; }
  .toggle { display: none; }
  nav.contents { display: block; }
}

main { min-width: 0; max-width: 760px; }
main:focus { outline: none; }
.trail { display: flex; flex-wrap: wrap; gap: 2px 6px; margin: 0 0 6px; padding: 0; list-style: none; font-size: 13px; color: var(--soft); }
.trail li + li::before { content: "›"; margin-right: 6px; }
h1 { font-size: 30px; line-height: 1.2; letter-spacing: -.015em; margin: 0 0 14px; }
h2, h3, h4, h5, h6 { line-height: 1.3; letter-spacing: -.005em; }
section.part { scroll-margin-top: var(--scroll-offset, 16px); }
section.part + section.part { margin-top: 28px; }
section.part > :is(h2, h3, h4, h5, h6) { display: flex; align-items: baseline; gap: 8px; margin-bottom: 10px; }
section.part > h2 { font-size: 21px; }
section.part > h3 { font-size: 17px; }
section.part > :is(h4, h5, h6) { font-size: 15px; }
section.part > :is(h2, h3, h4, h5, h6):focus { outline: none; }
.permalink { font-weight: 400; color: var(--soft); text-decoration: none; opacity: 0; }
:is(h2, h3, h4, h5, h6):hover .permalink, .permalink:focus-visible { opacity: 1; }
@media (hover: none) { .permalink { opacity: .7; } }
section.target > :is(h2, h3, h4, h5, h6) { animation: mark 1.8s ease-out; }
@keyframes mark { 0%, 40% { background: var(--wash); box-shadow: 0 0 0 6px var(--wash); } }
.article .md { font-size: 15.5px; line-height: 1.65; }
.linked { margin-top: 36px; padding: 14px 16px; background: var(--bg2); border-radius: 12px; font-size: 14px; }
.linked h2 { font-size: 13px; color: var(--soft); text-transform: uppercase; letter-spacing: .05em; margin-bottom: 6px; }
.linked ul { margin: 0; padding-left: 18px; }
.turn { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin-top: 28px; }
.turn a { display: block; padding: 11px 14px; border: 1px solid var(--line); border-radius: 12px; text-decoration: none; color: var(--text); font-weight: 600; }
.turn a:hover { border-color: var(--accent); background: var(--wash); }
.turn small { display: block; font-size: 12.5px; font-weight: 400; color: var(--soft); }
.turn .next { grid-column: 2; text-align: right; }

.cards, .results { list-style: none; margin: 14px 0 0; padding: 0; display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; }
.cards li, .results li { position: relative; border: 1px solid var(--line); border-radius: 12px; padding: 13px 16px; }
.cards li:hover, .results li:hover { border-color: var(--accent); }
.cards a, .results a { font-weight: 640; text-decoration: none; }
/* The whole card is the link. */
.cards a::after, .results a::after { content: ""; position: absolute; inset: 0; border-radius: 12px; }
.cards a:focus-visible, .results a:focus-visible { outline: none; }
.cards a:focus-visible::after, .results a:focus-visible::after { outline: 2px solid var(--link); outline-offset: 2px; }
.cards p { font-size: 14px; color: var(--soft); margin-top: 3px; }
.snippet { max-height: 6.2em; overflow: hidden; margin-top: 5px; font-size: 13.5px; line-height: 1.55; color: var(--soft); }
.snippet.long { -webkit-mask-image: linear-gradient(#000 60%, transparent); mask-image: linear-gradient(#000 60%, transparent); }
.snippet .md > * + * { margin-top: .4em; }
.snippet pre { padding: 4px 8px; }
.count { font-size: 13.5px; color: var(--soft); }
.empty { padding: 28px 18px; border: 1px dashed var(--line); border-radius: 14px; text-align: center; color: var(--soft); font-size: 14px; }
.empty .btn { margin-left: 8px; color: var(--text); }
@container (max-width: 460px) { h1 { font-size: 25px; } .turn { grid-template-columns: minmax(0, 1fr); } .turn .next { grid-column: 1; } }
@media (prefers-reduced-motion: reduce) { section.target > * { animation: none !important; } .toggle .icon { transition: none; } }
`

export class MultiPaaSHelpPages extends HTMLElement {
  static observedAttributes = ['accent', 'article', 'anchor']

  #built = false
  #queued = false
  #contents = null
  #shown = undefined      // the slug that is on the page
  #round = 0
  #searching = 0
  #timer = 0

  get base() { return (this.getAttribute('base') || '/api/help').replace(/\/$/, '') }

  connectedCallback() {
    if (!this.#built) this.#build()
    this.#later()
  }

  disconnectedCallback() { clearTimeout(this.#timer) }

  attributeChangedCallback(name, _, value) {
    if (name === 'accent') applyAccent(this, value)
    else if (this.#built) this.#later()
  }

  // The app sets article and anchor one after the other: look once both are in.
  #later() {
    if (this.#queued) return
    this.#queued = true
    queueMicrotask(() => { this.#queued = false; this.#route() })
  }

  #build() {
    this.#built = true
    const root = this.attachShadow({ mode: 'open' })
    adopt(root, BASE_CSS, MARKDOWN_CSS, CSS_TEXT)
    const navId = newId('contents')
    this.input = h('input', { type: 'search', 'aria-label': 'Search the documentation', placeholder: 'Search the docs', autocomplete: 'off',
      oninput: () => this.#type(),
      onkeydown: event => {
        if (event.key === 'Escape' && this.input.value) { event.preventDefault(); this.input.value = ''; this.#type() }
        event.stopPropagation()
      } })
    this.toggle = h('button', { type: 'button', class: 'btn toggle', 'aria-expanded': 'false', 'aria-controls': navId,
      onclick: () => this.#contentsShown(!this.nav.classList.contains('shown')) }, 'Contents', icon('chevron'))
    this.nav = h('nav', { class: 'contents', id: navId, 'aria-label': 'Contents' })
    this.article = h('div', { class: 'article' })
    this.found = h('div', { class: 'found', hidden: true })
    this.main = h('main', { tabindex: '-1' }, this.article, this.found)
    this.live = h('div', { class: 'sr', role: 'status', 'aria-live': 'polite' })
    root.append(h('div', { class: 'root' }, h('div', { class: 'layout' },
      h('div', {}, h('div', { class: 'search' }, icon('search'), this.input), this.toggle, this.nav), this.main), this.live))
    root.addEventListener('click', event => this.#click(event))
  }

  #contentsShown(show) {
    this.nav.classList.toggle('shown', show)
    this.toggle.setAttribute('aria-expanded', String(show))
  }

  #click(event) {
    const link = event.composedPath().find(node => node.localName === 'a')
    if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return
    const href = link.getAttribute('href') ?? ''
    // "#section" can't reach into a shadow root by itself.
    let id = href.slice(1)
    try { id = decodeURIComponent(id) } catch { /* as it's written */ }
    if (href.startsWith('#') && this.#section(id)) {
      event.preventDefault()
      this.#go(id)
      return
    }
    if (link.target === '_blank') return
    this.#contentsShown(false)
    // The results make way for the page. Not at once: the link must still be there while it's followed.
    if (this.found.contains(link)) setTimeout(() => { this.input.value = ''; this.#type() }, 0)
  }

  #message(text, retry) {
    return h('p', { class: 'empty' }, text, retry ? h('button', { type: 'button', class: 'btn', onclick: retry }, 'Try again') : null)
  }

  async #route() {
    const slug = this.getAttribute('article') || ''
    const round = ++this.#round
    if (this.input.value) { this.input.value = ''; this.#type() }
    if (!this.#contents) {
      try {
        const { articles = [] } = await request(this.base, '/articles')
        this.#contents = articles
      } catch (error) {
        if (round === this.#round) this.article.replaceChildren(this.#message(error.message, () => this.#route()))
        return
      }
    }
    if (round !== this.#round) return
    this.#tree(slug)
    this.#contentsShown(false)
    if (slug === this.#shown) { this.#go(this.getAttribute('anchor'), true); return }
    const moved = this.#shown !== undefined
    if (!slug) {
      this.#shown = slug
      this.#home()
      return
    }
    if (!moved) this.article.replaceChildren(this.#message('Loading…'))
    let article
    try {
      article = await request(this.base, `/articles/${encodeURIComponent(slug)}`)
    } catch (error) {
      if (round !== this.#round) return
      this.#shown = undefined
      this.article.replaceChildren(error.kind === 'missing' ? this.#message("That page couldn't be found. Pick one from the contents, or search.")
        : this.#message(error.message, () => this.#route()))
      return
    }
    if (round !== this.#round) return
    this.#shown = slug
    this.#render(article)
    this.live.textContent = article.title
    const anchor = this.getAttribute('anchor')
    if (anchor) requestAnimationFrame(() => this.#go(anchor, true))
    else if (moved && this.getBoundingClientRect().top < 0) this.scrollIntoView()
  }

  #section(id) {
    return id ? this.article.querySelector(`section.part[id="${CSS.escape(id)}"]`) : null
  }

  #go(anchor, quietly = false) {
    const section = this.#section(anchor)
    if (!section) return
    for (const other of this.article.querySelectorAll('.target')) other.classList.remove('target')
    void section.offsetWidth
    section.classList.add('target')
    section.scrollIntoView({ block: 'start', behavior: quietly || matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
    const heading = section.querySelector('h2, h3, h4, h5, h6') ?? section
    heading.setAttribute('tabindex', '-1')
    heading.focus({ preventScroll: true })
  }

  #tree(current) {
    const known = new Set(this.#contents.map(a => a.slug))
    const under = new Map()
    for (const article of this.#contents) {
      const parent = known.has(article.parent) ? article.parent : null
      if (!under.has(parent)) under.set(parent, [])
      under.get(parent).push(article)
    }
    const seen = new Set()
    const list = parent => {
      const items = (under.get(parent) ?? []).filter(a => !seen.has(a.slug)).sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
      return items.length ? h('ul', {}, items.map(a => {
        seen.add(a.slug)
        return h('li', {}, h('a', { href: safeUrl(a.url)?.href, 'aria-current': a.slug === current && 'page' }, a.title), list(a.slug))
      })) : null
    }
    this.nav.replaceChildren(list(null) ?? '')
  }

  #home() {
    const top = this.#contents.filter(a => !this.#contents.some(p => p.slug === a.parent)).sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
    if (!top.length) { this.article.replaceChildren(this.#message('There is no documentation yet.')); return }
    this.article.replaceChildren(h('h1', {}, 'Documentation'),
      h('ul', { class: 'cards' }, top.map(a => h('li', {}, h('a', { href: safeUrl(a.url)?.href }, a.title), a.summary ? h('p', {}, a.summary) : null))))
  }

  /** A link to another page, as the server names it or by its slug. */
  #pageLink(entry, ...children) {
    const known = this.#contents.find(a => a.slug === (entry.slug ?? entry))
    const url = safeUrl(entry.url ?? known?.url)
    return h('a', { href: url?.href }, ...children)
  }

  #title(entry) {
    const title = entry.title ?? entry.article ?? this.#contents.find(a => a.slug === (entry.slug ?? entry))?.title ?? String(entry.slug ?? entry)
    return entry.heading && entry.heading !== title ? `${title} › ${entry.heading}` : title
  }

  #render(article) {
    const trail = []
    for (let at = article.parent; at && trail.length < 8;) {
      const parent = this.#contents.find(a => a.slug === at)
      if (!parent) break
      trail.unshift(parent)
      at = parent.parent
    }
    const parts = article.sections.map(section => {
      const node = h('section', { class: 'part', id: section.anchor || undefined })
      let markdown = section.markdown ?? ''
      // The heading is written here, so the section's own isn't written again.
      const own = /^\s*#{1,6}[ \t]+(.*)(\n|$)/.exec(markdown)
      if (own && plainLine(own[1]) === plainLine(section.heading)) markdown = markdown.slice(own[0].length)
      const title = section.level <= 1 && plainLine(section.heading) === plainLine(article.title)
      if (section.heading && !title) {
        const url = safeUrl(section.url)
        node.append(h(`h${Math.min(6, Math.max(2, section.level || 2))}`, {}, plainLine(section.heading),
          url ? h('a', { class: 'permalink', href: url.href, 'aria-label': `Link to ${plainLine(section.heading)}` }, '#') : null))
      }
      const text = h('div', { class: 'md' })
      text.append(renderMarkdown(markdown, { level: Math.min(6, (section.level || 2) + 1) }))
      node.append(text)
      return node
    })
    const linked = article.linked_from ?? []
    const turn = (entry, name, label) => entry ? h('span', { class: name }, this.#pageLink(entry, h('small', {}, label), this.#title(entry))) : null
    this.article.replaceChildren(...[
      trail.length ? h('ol', { class: 'trail', 'aria-label': 'You are in' }, trail.map(a => h('li', {}, h('a', { href: safeUrl(a.url)?.href }, a.title)))) : null,
      h('h1', {}, article.title),
      ...parts,
      linked.length ? h('aside', { class: 'linked' }, h('h2', {}, 'Linked from'), h('ul', {}, linked.map(e => h('li', {}, this.#pageLink(e, this.#title(e)))))) : null,
      article.previous || article.next ? h('nav', { class: 'turn', 'aria-label': 'Previous and next page' },
        turn(article.previous, 'previous', 'Previous'), turn(article.next, 'next', 'Next')) : null,
    ].filter(Boolean))
  }

  #type() {
    clearTimeout(this.#timer)
    const words = this.input.value.trim()
    const turn = ++this.#searching
    if (!words) {
      this.found.hidden = true
      this.article.hidden = false
      this.found.replaceChildren()
      return
    }
    this.#timer = setTimeout(async () => {
      let results, problem
      try {
        ({ results } = await request(this.base, `/search?q=${encodeURIComponent(words.slice(0, 500))}&limit=8`))
      } catch (error) {
        problem = error.message
      }
      if (turn !== this.#searching) return
      this.article.hidden = true
      this.found.hidden = false
      if (problem) { this.found.replaceChildren(this.#message(problem, () => this.#type())); this.live.textContent = problem; return }
      const total = results.length ? `${results.length} ${results.length === 1 ? 'result' : 'results'}` : 'No results'
      this.live.textContent = total
      const list = h('ul', { class: 'results' }, results.map(result => {
        const snippet = h('div', { class: 'snippet md' })
        snippet.append(renderMarkdown(result.markdown ?? '', { links: false, level: 4 }))
        const url = safeUrl(result.url)
        return h('li', {}, h('a', { href: url?.href }, crumbs(result).join(' › ')), snippet)
      }))
      this.found.replaceChildren(h('p', { class: 'count' }, `${total} for “${words}”`),
        results.length ? list : this.#message('Try other words, or look through the contents.'))
      requestAnimationFrame(() => {
        for (const node of list.querySelectorAll('.snippet')) node.classList.toggle('long', node.scrollHeight > node.clientHeight + 2)
      })
    }, 220)
  }
}

if (!customElements.get('multipaas-help-pages')) customElements.define('multipaas-help-pages', MultiPaaSHelpPages)
