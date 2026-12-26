// <multipaas-help>: a small robot at the bottom right of an app, and its chat about that app.
// Attributes: base (default /api/help), theme (auto, light, dark), accent (a colour), offset (pixels from the bottom).
// Sends the event "help-hide" when the user chooses to hide it.
import { adopt, applyAccent, ask, BASE_CSS, h, icon, MARKDOWN_CSS, newId, plainText, randomId, renderMarkdown, request, showSource,
  sourceList, SOURCES_CSS, svg } from './markdown.js'

const PHONE = '(max-width: 480px)'
const STILL = '(prefers-reduced-motion: reduce)'
const KEEP = 20

/** The robot: a round head, a visor with two eyes and a small antenna. */
function robot() {
  return svg('svg', { class: 'robot', viewBox: '0 0 64 64', 'aria-hidden': 'true', focusable: 'false' },
    svg('path', { class: 'stem', d: 'M32 13V7' }),
    svg('circle', { class: 'bulb', cx: 32, cy: 6, r: 4 }),
    svg('rect', { class: 'ear', x: 3, y: 28, width: 9, height: 16, rx: 4.5 }),
    svg('rect', { class: 'ear', x: 52, y: 28, width: 9, height: 16, rx: 4.5 }),
    svg('rect', { class: 'head', x: 8, y: 12, width: 48, height: 47, rx: 21 }),
    svg('path', { class: 'shine', d: 'M16 24c3-6 9-8.500 15-8.500' }),
    svg('rect', { class: 'visor', x: 12.5, y: 23, width: 39, height: 20, rx: 10 }),
    svg('g', { class: 'look' },
      svg('g', { class: 'eyes' },
        svg('rect', { class: 'eye', x: 21.5, y: 28, width: 6.5, height: 10, rx: 3.25 }),
        svg('rect', { class: 'eye', x: 36, y: 28, width: 6.5, height: 10, rx: 3.25 }))),
    svg('path', { class: 'mouth', d: 'M27.500 49.500q4.500 3 9 0' }))
}

const CSS_TEXT = `
:host { position: fixed; right: 18px; bottom: var(--offset, 18px); z-index: 2147483000; display: block; width: 62px; height: 62px; }
.robot { display: block; overflow: visible; }
.robot .head { fill: var(--accent); }
.robot .ear { fill: var(--accent); filter: brightness(.78); }
.robot .stem { stroke: var(--accent); stroke-width: 3; filter: brightness(.78); }
.robot .bulb { fill: #5fe3c4; }
.robot .shine { fill: none; stroke: #fff; stroke-opacity: .35; stroke-width: 2.5; stroke-linecap: round; }
.robot .visor { fill: #12152b; stroke: #fff; stroke-opacity: .7; stroke-width: 1.8; }
.robot .eye { fill: #7ff5da; transform-box: fill-box; transform-origin: center; animation: blink 5.4s infinite; }
.robot .look { transition: transform .12s ease-out; }
.robot .mouth { fill: none; stroke: var(--on-accent); stroke-width: 2.2; stroke-linecap: round; opacity: .9; }
.thinking .robot .eyes { animation: scan 1.3s ease-in-out infinite alternate; }
.thinking .robot .bulb { animation: glow .7s ease-in-out infinite alternate; }
@keyframes blink { 0%, 93%, 100% { transform: scaleY(1); } 96% { transform: scaleY(.1); } }
@keyframes scan { from { transform: translateX(-3px); } to { transform: translateX(3px); } }
@keyframes glow { to { fill: #fff3a6; } }

.launcher { display: block; width: 62px; height: 62px; padding: 2px; border: 0; border-radius: 22px; background: none; }
.launcher .robot { width: 58px; height: 58px; filter: drop-shadow(0 5px 8px rgba(10, 12, 40, .32)); transform-origin: 50% 80%; transition: transform .2s; }
.launcher:hover .robot, .launcher:focus-visible .robot { transform: rotate(-7deg) scale(1.06); }

.panel { position: absolute; right: 0; bottom: 74px; display: flex; flex-direction: column; width: min(380px, calc(100vw - 36px));
  height: min(560px, calc(100vh - var(--offset, 18px) - 96px)); height: min(560px, calc(100dvh - var(--offset, 18px) - 96px));
  background: var(--bg); border: 1px solid var(--line); border-radius: 18px; box-shadow: var(--shadow); overflow: hidden; animation: rise .18s ease-out; }
@keyframes rise { from { opacity: 0; transform: translateY(8px); } }
.panel:focus { outline: none; }
header { display: flex; align-items: center; gap: 10px; padding: 10px 8px 10px 14px; border-bottom: 1px solid var(--line); }
header .robot { width: 34px; height: 34px; flex: none; }
header .name { flex: 1; min-width: 0; line-height: 1.25; }
header h2 { font-size: 15px; font-weight: 650; }
header p { font-size: 12px; color: var(--soft); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.menu { position: absolute; top: 52px; right: 42px; z-index: 2; min-width: 210px; padding: 5px; background: var(--bg); border: 1px solid var(--line); border-radius: 11px; box-shadow: var(--shadow); }
.menu button { width: 100%; padding: 8px 10px; border: 0; border-radius: 7px; background: none; text-align: left; font-size: 14px; }
.menu button:hover { background: var(--bg2); }
.confirm { position: absolute; inset: 0; z-index: 3; display: grid; place-content: center; gap: 8px; padding: 28px; background: var(--bg); text-align: center; }
.confirm h3 { font-size: 17px; }
.confirm p { color: var(--soft); font-size: 14px; }
.confirm div { display: flex; justify-content: center; gap: 8px; margin-top: 10px; }

.log { position: relative; flex: 1; overflow-y: auto; overscroll-behavior: contain; padding: 16px 14px; scrollbar-width: thin; }
.greeting { display: inline-block; max-width: 92%; padding: 10px 13px; background: var(--bg2); border-radius: 4px 14px 14px 14px; }
.suggestions { display: flex; flex-direction: column; align-items: flex-start; gap: 7px; margin: 12px 0 0; padding: 0; list-style: none; }
.suggestions button { padding: 7px 12px; border: 1px solid var(--line); border-radius: 18px; background: var(--bg); color: var(--link); font-size: 13.5px; text-align: left; line-height: 1.35; }
.suggestions button:hover { background: var(--wash); border-color: var(--accent); }
.turns { list-style: none; margin: 0; padding: 0; }
.turn { margin-top: 18px; }
.you { width: fit-content; max-width: 85%; margin-left: auto; padding: 9px 13px; background: var(--accent); color: var(--on-accent);
  border-radius: 14px 14px 4px 14px; white-space: pre-wrap; overflow-wrap: anywhere; }
.them { margin-top: 12px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; }
.them h3 { font-size: 11.5px; font-weight: 650; color: var(--soft); text-transform: uppercase; letter-spacing: .05em; margin-bottom: -3px; }
.wait { display: flex; align-items: center; gap: 9px; color: var(--soft); font-size: 13.5px; }
.dots { display: inline-flex; gap: 4px; }
.dots i { width: 6px; height: 6px; border-radius: 50%; background: var(--accent); animation: dot 1s infinite ease-in-out; }
.dots i:nth-child(2) { animation-delay: .15s; }
.dots i:nth-child(3) { animation-delay: .3s; }
@keyframes dot { 0%, 60%, 100% { opacity: .3; transform: none; } 30% { opacity: 1; transform: translateY(-3px); } }
.notice { padding: 9px 12px; border: 1px solid var(--warn-line); background: var(--warn-bg); color: var(--warn); border-radius: 10px; font-size: 13.5px; font-weight: 600; }
.problem { padding: 9px 12px; border: 1px solid var(--line); background: var(--bg2); border-radius: 10px; font-size: 14px; }
.problem .btn { display: flex; margin-top: 8px; }
.feedback { display: flex; align-items: center; gap: 2px; font-size: 12.5px; color: var(--soft); margin-top: -2px; }
.feedback span { margin-right: 6px; }
.feedback .iconbtn { width: 30px; height: 30px; }
.feedback .iconbtn[aria-pressed="true"] { background: var(--wash); color: var(--link); }
.feedback .iconbtn:disabled { opacity: 1; }

footer { padding: 10px 12px 8px; border-top: 1px solid var(--line); }
form { display: flex; align-items: flex-end; gap: 8px; padding: 4px 4px 4px 12px; border: 1px solid var(--control); border-radius: 14px; background: var(--bg); }
form:focus-within { border-color: var(--link); box-shadow: 0 0 0 1px var(--link); }
textarea { flex: 1; min-width: 0; height: 34px; max-height: 110px; padding: 6px 0; border: 0; background: none; resize: none; line-height: 22px; outline: none; }
textarea:focus-visible { outline: none; }
textarea::placeholder { color: var(--soft); }
.send { display: grid; place-items: center; width: 34px; height: 34px; flex: none; padding: 0; border: 0; border-radius: 10px; background: var(--accent); color: var(--on-accent); }
.fine { margin-top: 6px; font-size: 11.5px; color: var(--soft); text-align: center; }

@media ${PHONE} {
  :host { right: 12px; }
  .panel { position: fixed; inset: auto 0 0 0; width: 100%; height: calc(100vh - 28px); height: calc(100dvh - 28px); border-radius: 18px 18px 0 0; border-width: 1px 0 0; }
  .open .launcher { display: none; }
  textarea { font-size: 16px; }
  .iconbtn { width: 40px; height: 40px; }
  footer { padding-bottom: max(8px, env(safe-area-inset-bottom)); }
}
@media ${STILL} {
  .panel, .robot *, .launcher .robot, .dots i { animation: none !important; transition: none !important; }
  .launcher:hover .robot, .launcher:focus-visible .robot { transform: none; }
}
`

export class MultiPaaSHelp extends HTMLElement {
  static observedAttributes = ['accent', 'offset']

  #turns = []
  #open = false
  #config = null
  #loading = null
  #stop = new AbortController()
  #built = false
  #frame = 0

  get base() { return (this.getAttribute('base') || '/api/help').replace(/\/$/, '') }
  get #store() { return `multipaas-help:${this.base}` }

  connectedCallback() {
    if (this.#stop.signal.aborted) this.#stop = new AbortController()
    if (!this.#built) this.#build()
    this.#restore()
    document.addEventListener('pointermove', this.#follow, { passive: true })
  }

  disconnectedCallback() {
    document.removeEventListener('pointermove', this.#follow)
    cancelAnimationFrame(this.#frame)
    this.#stop.abort()
  }

  attributeChangedCallback(name, _, value) {
    if (name === 'accent') applyAccent(this, value)
    else if (Number.isFinite(parseFloat(value))) this.style.setProperty('--offset', `${parseFloat(value)}px`)
    else this.style.removeProperty('--offset')
  }

  #build() {
    this.#built = true
    const root = this.attachShadow({ mode: 'open' })
    adopt(root, BASE_CSS, MARKDOWN_CSS, SOURCES_CSS, CSS_TEXT)
    const panelId = newId('panel'), titleId = newId('title')

    this.launcher = h('button', { type: 'button', class: 'launcher', 'aria-label': 'Open the help assistant', 'aria-expanded': 'false', 'aria-controls': panelId,
      onclick: () => this.#open ? this.close() : this.open() }, robot())
    this.sub = h('p', {}, 'Ask about this app')
    this.newButton = h('button', { type: 'button', class: 'iconbtn', 'aria-label': 'New chat', title: 'New chat', onclick: () => this.#newChat() }, icon('compose'))
    this.moreButton = h('button', { type: 'button', class: 'iconbtn', 'aria-label': 'More options', title: 'More options', 'aria-expanded': 'false',
      onclick: () => this.#menu(this.menu.hidden) }, icon('more'))
    this.menu = h('div', { class: 'menu', hidden: true }, h('button', { type: 'button', onclick: () => this.#confirmHide(true) }, 'Hide the assistant'))
    const confirmTitle = newId('confirm')
    this.confirm = h('div', { class: 'confirm', role: 'alertdialog', 'aria-labelledby': confirmTitle, hidden: true },
      h('h3', { id: confirmTitle }, 'Hide the assistant?'),
      h('p', {}, 'You can switch it on again in settings.'),
      h('div', {},
        this.cancelHide = h('button', { type: 'button', class: 'btn', onclick: () => this.#confirmHide(false) }, 'Cancel'),
        h('button', { type: 'button', class: 'btn primary', onclick: () => this.#hide() }, 'Hide')))

    this.greeting = h('p', { class: 'greeting' }, 'Hi! Ask me how something works.')
    this.suggestions = h('ul', { class: 'suggestions', 'aria-label': 'Suggested questions' })
    this.list = h('ol', { class: 'turns', 'aria-label': 'Conversation' })
    this.log = h('div', { class: 'log' }, this.greeting, this.suggestions, this.list)

    this.input = h('textarea', { rows: '1', maxlength: '2000', placeholder: 'Ask a question', 'aria-label': 'Your question',
      oninput: () => this.#grow(),
      onkeydown: event => {
        if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); this.#submit() }
      } })
    this.send = h('button', { type: 'submit', class: 'send', 'aria-label': 'Send' }, icon('send'))
    const form = h('form', { onsubmit: event => { event.preventDefault(); this.#submit() } }, this.input, this.send)

    this.panel = h('section', { class: 'panel', id: panelId, role: 'dialog', 'aria-labelledby': titleId, tabindex: '-1', hidden: true },
      h('header', {}, robot(), h('div', { class: 'name' }, h('h2', { id: titleId }, 'Help'), this.sub),
        this.newButton, this.moreButton,
        h('button', { type: 'button', class: 'iconbtn', 'aria-label': 'Close', title: 'Close', onclick: () => this.close() }, icon('close'))),
      this.menu, this.log,
      h('footer', {}, form, h('p', { class: 'fine' }, 'Written by AI from the documentation. It can be wrong.')),
      this.confirm)
    this.live = h('div', { class: 'sr', 'aria-live': 'polite', role: 'status' })
    this.wrap = h('div', { class: 'root' }, this.panel, this.launcher, this.live)
    root.append(this.wrap)

    // Keys typed here are for the assistant, not for the app's shortcuts (a game, say).
    for (const type of ['keydown', 'keyup', 'keypress']) this.addEventListener(type, event => event.stopPropagation())
    this.addEventListener('keydown', event => this.#key(event))
    this.panel.addEventListener('click', event => {
      const path = event.composedPath()
      if (!path.includes(this.menu) && !path.includes(this.moreButton)) this.#menu(false)
      // On a phone the sheet covers the app: following a link to a page puts it away.
      const link = path.find(node => node.localName === 'a')
      if (link && link.target !== '_blank' && matchMedia(PHONE).matches) this.close(false)
    })
  }

  #key(event) {
    if (!this.#open) return
    if (event.key === 'Escape') {
      event.preventDefault()
      if (!this.confirm.hidden) this.#confirmHide(false)
      else if (!this.menu.hidden) { this.#menu(false); this.moreButton.focus() }
      else this.close()
    } else if (event.key === 'Tab' && (matchMedia(PHONE).matches || !this.confirm.hidden)) {
      // Keeps the focus in the sheet or the question that covers everything else.
      const scope = this.confirm.hidden ? this.panel : this.confirm
      const all = [...scope.querySelectorAll('button, a[href], textarea, [tabindex="0"]')].filter(n => !n.disabled && n.getClientRects().length)
      const at = all.indexOf(this.shadowRoot.activeElement)
      const next = event.shiftKey ? (at <= 0 ? all.length - 1 : -1) : (at === all.length - 1 ? 0 : -1)
      if (next >= 0) { event.preventDefault(); all[next].focus() }
    }
  }

  open(focus = true) {
    this.#open = true
    this.panel.hidden = false
    this.wrap.classList.add('open')
    this.launcher.setAttribute('aria-expanded', 'true')
    this.launcher.setAttribute('aria-label', 'Close the help assistant')
    this.#look(0, 0)
    this.#load()
    this.#save()
    this.#grow()
    if (focus) (matchMedia('(pointer: coarse)').matches ? this.panel : this.input).focus({ preventScroll: true })
  }

  close(focus = true) {
    this.#open = false
    this.#menu(false)
    this.confirm.hidden = true
    this.panel.hidden = true
    this.wrap.classList.remove('open')
    this.launcher.setAttribute('aria-expanded', 'false')
    this.launcher.setAttribute('aria-label', 'Open the help assistant')
    this.#save()
    if (focus) this.launcher.focus({ preventScroll: true })
  }

  #menu(show) {
    this.menu.hidden = !show
    this.moreButton.setAttribute('aria-expanded', String(show))
    if (show) this.menu.querySelector('button').focus()
  }

  #confirmHide(show) {
    this.#menu(false)
    this.confirm.hidden = !show
    ;(show ? this.cancelHide : this.moreButton).focus()
  }

  #hide() {
    this.close(false)
    this.dispatchEvent(new CustomEvent('help-hide', { bubbles: true, composed: true }))
  }

  async #load() {
    if (this.#config || this.#loading) return
    this.#loading = request(this.base, '/config')
    try {
      this.#config = await this.#loading
      const { app, greeting, suggestions = [] } = this.#config
      if (app) this.sub.textContent = `Ask about ${app}`
      if (greeting) this.greeting.textContent = greeting
      this.suggestions.replaceChildren(...suggestions.map(text =>
        h('li', {}, h('button', { type: 'button', onclick: () => { this.#ask(text); this.input.focus({ preventScroll: true }) } }, text))))
      this.suggestions.hidden = this.#turns.length > 0
    } catch {
      // The greeting stays as it is, and the next time it's opened this is tried again.
    } finally {
      this.#loading = null
    }
  }

  #grow() {
    this.input.style.height = '34px'
    if (this.input.value) this.input.style.height = `${Math.min(110, this.input.scrollHeight)}px`
    this.#sendable()
  }

  get #busy() { return this.#turns.some(turn => turn.pending) }

  #sendable() {
    this.send.disabled = this.#busy || !this.input.value.trim()
  }

  #submit() {
    const text = this.input.value.trim()
    if (!text || this.#busy) return
    this.input.value = ''
    this.#grow()
    this.#ask(text)
  }

  #history() {
    return this.#turns.filter(t => t.result?.status === 'done').flatMap(t => [
      { role: 'user', content: t.question },
      { role: 'assistant', content: (t.result.answer || "The documentation doesn't cover this.").slice(0, 4000) },
    ]).slice(-6)
  }

  #ask(question) {
    if (this.#busy) return
    // The app's own server puts its user's id in the place of this one.
    const turn = { question, body: { request_id: randomId(), user_id: 'browser', question, kind: 'answer', history: this.#history() } }
    this.#turns.push(turn)
    this.suggestions.hidden = true
    this.#addTurn(turn)
    this.#run(turn)
  }

  async #run(turn) {
    const signal = this.#stop.signal
    turn.pending = true
    delete turn.error
    this.#draw(turn)
    this.#scroll(turn)
    this.#busyChanged()
    this.#save()
    this.live.textContent = 'Looking through the documentation.'
    const slow = setTimeout(() => turn.waitText && (turn.waitText.textContent = 'Still working on it'), 7000)
    try {
      const result = await ask(this.base, { body: turn.body, id: turn.id, signal, onId: id => { turn.id = id; this.#save() } })
      turn.result = result
    } catch (error) {
      if (signal.aborted) { turn.pending = false; return }
      turn.error = { message: error.message, kind: error.kind }
    } finally {
      clearTimeout(slow)
    }
    if (!this.#turns.includes(turn)) return
    turn.pending = false
    this.#draw(turn)
    this.#scroll(turn)
    this.#busyChanged()
    this.#save()
    this.#announce(turn)
  }

  #announce(turn) {
    const { result, error } = turn
    if (error) this.live.textContent = error.message
    else if (result.status === 'failed') this.live.textContent = "An answer couldn't be written. The closest pages are listed."
    else if (result.outcome === 'not_covered') this.live.textContent = "The documentation doesn't cover this. The closest pages are listed."
    else {
      const sources = result.citations?.length
      this.live.textContent = `${plainText(result.answer)}${sources ? ` ${sources} ${sources === 1 ? 'source' : 'sources'} below.` : ''}`
    }
  }

  #busyChanged() {
    this.wrap.classList.toggle('thinking', this.#busy)
    this.#sendable()
  }

  #addTurn(turn) {
    turn.them = h('div', { class: 'them' })
    turn.node = h('li', { class: 'turn' }, h('div', { class: 'you' }, h('span', { class: 'sr' }, 'You asked: '), turn.question), turn.them)
    this.list.append(turn.node)
  }

  #scroll(turn) {
    this.log.scrollTop = turn.node.offsetTop - 10
  }

  #retry(turn) {
    if (this.#busy) return
    // After a timeout the question is still being worked on: ask after it instead of asking again.
    if (turn.error?.kind !== 'timeout' && turn.result) { delete turn.id; delete turn.result; turn.body = { ...turn.body, request_id: randomId() } }
    if (turn.error?.kind === 'missing') delete turn.id
    this.#run(turn)
    this.input.focus({ preventScroll: true })
  }

  #draw(turn) {
    const { them, result, error } = turn
    turn.waitText = null
    if (turn.pending) {
      turn.waitText = h('span', {}, 'Looking through the documentation')
      them.replaceChildren(h('div', { class: 'wait' }, h('span', { class: 'dots', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')), turn.waitText))
      return
    }
    const again = label => h('button', { type: 'button', class: 'btn', onclick: () => this.#retry(turn) }, label)
    if (error || !result) {
      them.replaceChildren(h('div', { class: 'problem' }, error?.message ?? 'This question was interrupted.',
        again(error?.kind === 'timeout' ? 'Check again' : 'Try again')))
      return
    }
    const closest = label => result.closest?.length ? [h('h3', {}, label), sourceList(result.closest, label)] : []
    const answer = () => {
      const node = h('div', { class: 'md' })
      node.append(renderMarkdown(result.answer ?? '', { citations: (result.citations ?? []).map(c => c.n), onCite: n => showSource(them, n), level: 3 }))
      return node
    }
    if (result.status === 'failed') {
      them.replaceChildren(h('div', { class: 'problem' }, "I couldn't write an answer this time.", again('Try again')), ...closest('These pages may help'))
      return
    }
    const parts = []
    if (result.outcome === 'not_covered') {
      parts.push(h('p', { class: 'notice' }, "The documentation doesn't cover this"))
      if (result.answer) parts.push(answer())
      parts.push(...closest('Closest pages'))
    } else {
      parts.push(answer())
      if (result.citations?.length) parts.push(sourceList(result.citations))
    }
    if (result.outcome !== 'refused') parts.push(this.#feedback(turn))
    them.replaceChildren(...parts)
  }

  #feedback(turn) {
    const said = h('span', {}, turn.result.helpful === null || turn.result.helpful === undefined ? 'Did this help?' : 'Thanks for telling us.')
    const buttons = [true, false].map(helpful => h('button', { type: 'button', class: 'iconbtn', 'aria-label': helpful ? 'Yes, this helped' : "No, this didn't help",
      'aria-pressed': String(turn.result.helpful === helpful), onclick: () => rate(helpful) }, icon(helpful ? 'up' : 'down')))
    const rate = async helpful => {
      const before = turn.result.helpful ?? null
      const press = value => buttons.forEach((b, k) => b.setAttribute('aria-pressed', String(value === (k === 0))))
      press(helpful)
      try {
        await request(this.base, `/questions/${encodeURIComponent(turn.result.id)}/rating`, { method: 'POST', body: { helpful } })
        turn.result.helpful = helpful
        said.textContent = this.live.textContent = 'Thanks for telling us.'
        this.#save()
      } catch (error) {
        press(before)
        said.textContent = this.live.textContent = "That couldn't be saved."
      }
    }
    return h('div', { class: 'feedback', role: 'group', 'aria-label': 'Did this help?' }, said, buttons)
  }

  #newChat() {
    this.#stop.abort()
    this.#stop = new AbortController()
    this.#turns = []
    this.list.replaceChildren()
    this.suggestions.hidden = false
    this.live.textContent = 'New chat.'
    this.log.scrollTop = 0
    this.#busyChanged()
    this.#save()
    this.input.focus({ preventScroll: true })
  }

  #save() {
    const turns = this.#turns.slice(-KEEP).map(({ question, body, id, result, error }) => ({ question, body, id, result, error }))
    try { sessionStorage.setItem(this.#store, JSON.stringify({ open: this.#open, turns })) } catch { /* storage is off or full */ }
  }

  /** The conversation, and whether it was open, as they were on the page before. */
  #restore() {
    let saved
    try { saved = JSON.parse(sessionStorage.getItem(this.#store)) } catch { /* nothing usable was kept */ }
    this.#turns = Array.isArray(saved?.turns) ? saved.turns : []
    this.list.replaceChildren()
    this.suggestions.hidden = this.#turns.length > 0
    for (const turn of this.#turns) {
      this.#addTurn(turn)
      this.#draw(turn)
    }
    this.#busyChanged()
    if (saved?.open) {
      this.open(false)
      if (this.#turns.length) requestAnimationFrame(() => this.#scroll(this.#turns.at(-1)))
    }
    const waiting = this.#turns.find(turn => !turn.result && !turn.error && turn.body)
    if (waiting) this.#run(waiting)
  }

  #look(x, y) {
    this.launcher.querySelector('.look').style.transform = `translate(${x}px, ${y}px)`
  }

  #follow = event => {
    if (this.#open || this.#frame || event.pointerType === 'touch' || matchMedia(STILL).matches) return
    this.#frame = requestAnimationFrame(() => {
      this.#frame = 0
      const box = this.launcher.getBoundingClientRect()
      const dx = event.clientX - (box.left + box.width / 2), dy = event.clientY - (box.top + box.height / 2)
      const far = Math.hypot(dx, dy) || 1
      const reach = Math.min(1, far / 160)
      this.#look((dx / far * 3 * reach).toFixed(2), (dy / far * 2.2 * reach).toFixed(2))
    })
  }
}

if (!customElements.get('multipaas-help')) customElements.define('multipaas-help', MultiPaaSHelp)
