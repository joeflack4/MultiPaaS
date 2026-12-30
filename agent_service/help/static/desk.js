// <multipaas-help-desk>: for the support team. Draft replies, see whether that helps, what the documentation
// doesn't cover, and how good the answers are. Nothing here sends anything to a customer.
// Attributes: base (default /api/help), theme, accent, staff (the name decisions are recorded under).
import { adopt, applyAccent, ask, BASE_CSS, h, icon, MARKDOWN_CSS, newId, randomId, renderMarkdown, request, safeUrl,
  sourceList, SOURCES_CSS, svg } from './markdown.js'

const TABS = [['draft', 'Draft a reply'], ['helping', 'Is it helping?'], ['unanswered', 'Unanswered questions'], ['quality', 'Quality']]
const SERIES = [['answered', 'Answered'], ['not_covered', 'Not covered'], ['other', 'Refused or failed'], ['drafts', 'Drafts']]
const DECISIONS = { used: 'Used as written', edited: 'Edited, then used', discarded: 'Thrown away' }

const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`
const percent = value => `${Math.round(value * 100)}%`
const date = (value, options = { month: 'short', day: 'numeric' }) => {
  const at = new Date(/^\d{4}-\d\d-\d\d$/.test(value) ? `${value}T12:00:00` : value)
  return Number.isNaN(at.getTime()) ? String(value ?? '') : at.toLocaleDateString('en-US', options)
}

const CSS_TEXT = `
:host { display: block; }
.root { container-type: inline-size; }
.top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.top h2 { font-size: 22px; line-height: 1.25; letter-spacing: -.01em; }
.top label { display: flex; align-items: center; gap: 8px; font-size: 13.5px; color: var(--soft); }
select, textarea { border: 1px solid var(--control); border-radius: 9px; background: var(--bg); color: var(--text); }
select { min-height: 36px; padding: 4px 8px; font-size: 14px; max-width: 100%; }
textarea { display: block; width: 100%; padding: 10px 12px; line-height: 1.55; resize: vertical; }
textarea::placeholder { color: var(--soft); }
.tabs { display: flex; gap: 2px; overflow-x: auto; border-bottom: 1px solid var(--line); margin-bottom: 20px; scrollbar-width: none; }
.tabs button { flex: none; padding: 9px 12px; border: 0; border-bottom: 2px solid transparent; background: none; color: var(--soft); font-weight: 580; font-size: 14px; }
.tabs button:hover { color: var(--text); }
.tabs button:focus-visible { outline-offset: -3px; }
.tabs button[aria-selected="true"] { color: var(--text); border-bottom-color: var(--accent); }
[role="tabpanel"] > * + * { margin-top: 20px; }
[role="tabpanel"]:focus { outline: none; }
h3 { font-size: 16px; line-height: 1.35; }
.label { display: block; font-weight: 620; font-size: 14px; margin-bottom: 6px; }
.soft { color: var(--soft); font-size: 13.5px; }
.card { border: 1px solid var(--line); border-radius: 14px; background: var(--bg); padding: 16px; }
.row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.row.between { justify-content: space-between; }
.composer .row.between { margin-bottom: 8px; }
.composer .row.between .label { margin: 0; }
.composer > .row:last-child { margin-top: 12px; }
.composer select { min-width: 0; }
.notice { padding: 10px 13px; border: 1px solid var(--warn-line); background: var(--warn-bg); color: var(--warn); border-radius: 10px; font-size: 14px; }
.done { padding: 10px 13px; background: var(--good-bg); color: var(--good); border-radius: 10px; font-size: 14px; font-weight: 560; }
.problem { padding: 12px 14px; background: var(--bad-bg); color: var(--bad); border-radius: 10px; font-size: 14px; }
.problem .btn { margin-left: 10px; color: var(--text); }
.empty { padding: 28px 18px; border: 1px dashed var(--line); border-radius: 14px; text-align: center; color: var(--soft); font-size: 14px; }
.result { display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; align-items: start; }
.result > div > * + * { margin-top: 12px; }
.draft textarea { min-height: 260px; }
.asked { font-size: 13.5px; color: var(--soft); }
@container (min-width: 780px) { .result { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); } }

.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 10px; margin: 10px 0 0; }
.tiles > div { display: flex; flex-direction: column-reverse; justify-content: flex-end; border: 1px solid var(--line); border-radius: 12px; padding: 11px 13px; }
.tiles dt { color: var(--soft); font-size: 12.5px; line-height: 1.35; }
.tiles dd { margin: 0; font-size: 26px; line-height: 1.25; font-weight: 660; letter-spacing: -.01em; }
.group > p { margin-top: 2px; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; margin: 6px 0 8px; padding: 0; list-style: none; font-size: 13px; color: var(--soft); }
.legend li { display: flex; align-items: center; gap: 6px; }
.legend i { width: 10px; height: 10px; border-radius: 3px; }
.answered { background: var(--c1); fill: var(--c1); }
.not_covered { background: var(--c2); fill: var(--c2); }
.other { background: var(--c3); fill: var(--c3); }
.drafts { background: var(--c4); fill: var(--c4); }
.chart svg { display: block; width: 100%; overflow: visible; }
.chart text { fill: var(--soft); font-size: 11px; }
.chart .grid { stroke: var(--line); stroke-width: 1; }
.chart .day { fill: transparent; }
.chart .day:hover { fill: var(--text); fill-opacity: .06; }
.chart h4 { margin: 14px 0 4px; font-size: 13px; font-weight: 620; }
details > summary { cursor: pointer; }
.chart details { margin-top: 10px; font-size: 13.5px; }
.scroll { overflow: auto; max-height: 280px; margin-top: 8px; border: 1px solid var(--line); border-radius: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
th, td { padding: 6px 10px; border-bottom: 1px solid var(--line); text-align: right; }
th:first-child, td:first-child { text-align: left; }
thead th { position: sticky; top: 0; background: var(--bg2); }
tbody tr:last-child td { border-bottom: 0; }

.columns { display: grid; grid-template-columns: minmax(0, 1fr); gap: 20px; align-items: start; }
@container (min-width: 780px) { .columns { grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); } }
.list { list-style: none; margin: 10px 0 0; padding: 0; }
.pages li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 3px 12px; padding: 8px 0; border-bottom: 1px solid var(--line); font-size: 14px; }
.pages svg { grid-column: 1 / -1; width: 100%; height: 5px; }
.pages rect { fill: var(--bg2); }
.pages rect + rect { fill: var(--c1); }
.recent > li { border: 1px solid var(--line); border-radius: 12px; margin-bottom: 8px; }
.recent summary { display: flex; align-items: center; gap: 10px; padding: 10px 13px; list-style: none; font-size: 14px; }
.recent summary::-webkit-details-marker { display: none; }
.recent summary > .icon { width: 15px; height: 15px; color: var(--soft); transition: transform .15s; }
.recent details[open] summary > .icon { transform: rotate(90deg); }
.recent summary span { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tag { flex: none; padding: 1px 9px; border-radius: 20px; background: var(--bg2); color: var(--soft); font-size: 12px; font-style: normal; font-weight: 620; white-space: nowrap; }
.tag.used { background: var(--good-bg); color: var(--good); }
.tag.edited { background: var(--wash); color: var(--link); }
.tag.discarded { background: var(--bad-bg); color: var(--bad); }
.detail { padding: 0 13px 13px; }
.detail > * + * { margin-top: 10px; }
.pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 10px; }
.pair h4 { margin: 0 0 4px; font-size: 12px; color: var(--soft); text-transform: uppercase; letter-spacing: .05em; }
.text { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--bg2); border-radius: 9px; padding: 9px 11px; font-size: 13.5px; }

.questions > li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px 16px; align-items: start; padding: 14px 16px; border: 1px solid var(--line); border-radius: 12px; margin-bottom: 8px; }
.questions h4 { margin: 0; font-size: 15px; font-weight: 620; }
.questions p { font-size: 13.5px; color: var(--soft); margin-top: 3px; }
.questions ul { margin: 6px 0 0; padding-left: 18px; font-size: 13.5px; color: var(--soft); }
@container (max-width: 520px) { .questions > li { grid-template-columns: minmax(0, 1fr); } .questions .btn { justify-self: start; } }

.numbers { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(250px, 100%), 1fr)); gap: 10px; list-style: none; padding: 0; }
.numbers li { border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
.numbers h4 { margin: 0; font-size: 14px; font-weight: 620; }
.numbers strong { display: block; font-size: 30px; line-height: 1.3; font-weight: 660; }
.numbers p { font-size: 13.5px; color: var(--soft); margin-top: 4px; }
@media (prefers-reduced-motion: reduce) { .recent summary > .icon { transition: none; } }
`

export class MultiPaaSHelpDesk extends HTMLElement {
  static observedAttributes = ['accent']

  #built = false
  #tab = 'draft'
  #days = 30
  #report = null
  #asked = 0
  #writing = false
  #config = null
  #stop = new AbortController()
  #observer = null

  get base() { return (this.getAttribute('base') || '/api/help').replace(/\/$/, '') }
  get staff() { return this.getAttribute('staff') || 'Staff' }

  connectedCallback() {
    if (this.#stop.signal.aborted) this.#stop = new AbortController()
    if (!this.#built) this.#build()
    this.#loadConfig()
  }

  disconnectedCallback() {
    this.#stop.abort()
    this.#observer?.disconnect()
  }

  attributeChangedCallback(name, _, value) { applyAccent(this, value) }

  #build() {
    this.#built = true
    const root = this.attachShadow({ mode: 'open' })
    adopt(root, BASE_CSS, MARKDOWN_CSS, SOURCES_CSS, CSS_TEXT)
    this.period = h('label', { hidden: true }, 'Period', h('select', { onchange: event => { this.#days = Number(event.target.value); this.#report = null; this.#show() } },
      [7, 30, 90].map(n => h('option', { value: n, selected: n === this.#days }, `Last ${n} days`))))
    this.tabs = {}
    this.panels = {}
    for (const [key, name] of TABS) {
      const tab = newId('tab'), panel = newId('tabpanel')
      this.tabs[key] = h('button', { type: 'button', role: 'tab', id: tab, 'aria-controls': panel, onclick: event => { this.#select(key); event.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' }) } }, name)
      this.panels[key] = h('div', { role: 'tabpanel', id: panel, 'aria-labelledby': tab, tabindex: '0', hidden: true })
    }
    const list = h('div', { class: 'tabs', role: 'tablist', 'aria-label': 'Help desk', onkeydown: event => this.#arrows(event) }, Object.values(this.tabs))
    this.live = h('div', { class: 'sr', role: 'status', 'aria-live': 'polite' })
    root.append(h('div', { class: 'root' }, h('div', { class: 'top' }, h('h2', {}, 'Help desk'), this.period), list, Object.values(this.panels), this.live))
    this.#buildDraft()
    this.#select('draft')
  }

  #arrows(event) {
    const keys = TABS.map(([key]) => key)
    const at = keys.indexOf(this.#tab)
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: keys.length - 1 }[event.key]
    if (to === undefined) return
    event.preventDefault()
    const key = keys[(to + keys.length) % keys.length]
    this.#select(key)
    this.tabs[key].focus()
  }

  #select(key) {
    // Another tab gets fresh numbers: decisions made meanwhile count.
    if (key !== this.#tab) this.#report = null
    this.#tab = key
    for (const [name] of TABS) {
      this.tabs[name].setAttribute('aria-selected', String(name === key))
      this.tabs[name].setAttribute('tabindex', name === key ? '0' : '-1')
      this.panels[name].hidden = name !== key
    }
    this.period.hidden = key === 'draft' || key === 'quality'
    this.#show()
  }

  // ------------------------------------------------------------ Draft a reply

  async #loadConfig() {
    if (this.#config) return
    try { this.#config = await request(this.base, '/config') } catch { return }
    const samples = this.#config.samples ?? []
    this.sample.replaceChildren(h('option', { value: '' }, 'Try a made-up sample…'), ...samples.map((s, k) => h('option', { value: k }, s.title)))
    this.sample.hidden = !samples.length
  }

  #buildDraft() {
    const id = newId('message')
    this.sample = h('select', { 'aria-label': 'Made-up sample messages', hidden: true, onchange: () => {
      const sample = this.#config.samples[this.sample.value]
      if (sample) this.message.value = sample.message
      this.write.disabled = !this.message.value.trim()
    } })
    this.message = h('textarea', { id, rows: '6', maxlength: '4000', placeholder: "Paste the customer's message here",
      oninput: () => { this.write.disabled = !this.message.value.trim() } })
    this.write = h('button', { type: 'submit', class: 'btn primary', disabled: true }, 'Write a draft')
    const form = h('form', { class: 'card composer', onsubmit: event => { event.preventDefault(); this.#draft() } },
      h('div', { class: 'row between' }, h('label', { class: 'label', for: id }, "Customer's message"), this.sample),
      this.message,
      h('div', { class: 'row' }, this.write, h('span', { class: 'soft' }, 'Nothing is sent to the customer. You copy the reply and send it yourself.')))
    this.output = h('div', {}, h('p', { class: 'empty' }, 'The draft will appear here, with the parts of the documentation it came from.'))
    this.panels.draft.append(form, this.output)
  }

  async #draft(again) {
    const message = this.message.value.trim()
    if (this.#writing || (!message && !again)) return
    this.#writing = true
    const body = again?.body ?? { request_id: randomId(), user_id: 'browser', question: message, kind: 'reply', history: [] }
    const signal = this.#stop.signal
    let id = again?.id
    this.write.disabled = true
    this.output.replaceChildren(h('p', { class: 'empty' }, 'Reading the documentation and writing a draft…'))
    this.live.textContent = 'Writing a draft.'
    try {
      const question = await ask(this.base, { body, id, signal, onId: value => { id = value } })
      this.#showDraft(question)
    } catch (error) {
      if (signal.aborted) return
      this.output.replaceChildren(h('p', { class: 'problem' }, error.message,
        h('button', { type: 'button', class: 'btn', onclick: () => this.#draft({ body, id: error.kind === 'timeout' ? id : undefined }) },
          error.kind === 'timeout' ? 'Check again' : 'Try again')))
      this.live.textContent = error.message
    } finally {
      this.#writing = false
      this.write.disabled = !this.message.value.trim()
    }
  }

  #showDraft(question) {
    const failed = question.status === 'failed'
    const uncovered = question.outcome === 'not_covered'
    const sources = failed || uncovered ? question.closest ?? [] : question.citations ?? []
    const heading = failed || uncovered ? 'Closest pages' : 'Sources'
    const side = h('div', {}, h('h3', {}, heading), sources.length ? sourceList(sources, heading) : h('p', { class: 'soft' }, 'None.'))
    const text = question.reply_text ?? (uncovered ? question.answer : null)
    let main
    if (failed) {
      main = h('div', {}, h('p', { class: 'problem' }, "A draft couldn't be written this time. These pages may help you answer.",
        h('button', { type: 'button', class: 'btn', onclick: () => this.#draft() }, 'Try again')))
    } else if (!text) {
      const note = h('div', { class: 'notice md' })
      note.append(renderMarkdown(question.answer || 'No draft was written for this message.', { links: false }))
      main = h('div', {}, note)
    } else {
      main = this.#editor(question, text, uncovered)
    }
    this.output.replaceChildren(h('div', { class: 'result' }, main, side))
    // The whole draft is in view: nothing of it is used unread.
    const box = main.querySelector('textarea')
    if (box) box.style.height = `${box.scrollHeight + 2}px`
    this.live.textContent = failed ? "A draft couldn't be written." : 'The draft is ready.'
  }

  #editor(question, original, uncovered) {
    const id = newId('draft')
    const box = h('textarea', { id, rows: '12', maxlength: '16000' })
    box.value = original
    const status = h('div', { role: 'status' })
    const say = (kind, text) => status.replaceChildren(h('p', { class: kind }, text))
    const decide = body => request(this.base, `/questions/${encodeURIComponent(question.id)}/decision`, { method: 'POST', body })
    const use = h('button', { type: 'button', class: 'btn primary' }, icon('copy'), 'Use this reply')
    const discard = h('button', { type: 'button', class: 'btn' }, 'Throw away')
    use.addEventListener('click', async () => {
      const text = box.value
      let copied = true
      try { await navigator.clipboard.writeText(text) } catch { copied = false; box.select() }
      use.disabled = discard.disabled = true
      const changed = text.trim() !== original.trim()
      const did = copied ? 'Copied' : "Couldn't copy by itself: the text is selected, so copy it now"
      try {
        await decide({ decision: changed ? 'edited' : 'used', text, by: this.staff })
        this.#report = null
        say('done', `${did}. Recorded as ${changed ? 'edited, then used' : 'used as written'}. Nothing was sent: paste it into your message to the customer.`)
      } catch (error) {
        say('problem', `${did}, but it couldn't be recorded. ${error.message}`)
      }
      use.disabled = false
      use.focus()
    })
    discard.addEventListener('click', async () => {
      use.disabled = discard.disabled = true
      try {
        await decide({ decision: 'discarded', text: box.value, by: this.staff })
        this.#report = null
        this.output.replaceChildren(h('p', { class: 'empty' }, 'Draft thrown away. Nothing was sent.'))
        this.live.textContent = 'Draft thrown away.'
        this.message.focus()
      } catch (error) {
        use.disabled = discard.disabled = false
        say('problem', `That couldn't be recorded. ${error.message}`)
      }
    })
    return h('div', { class: 'draft' },
      uncovered ? h('p', { class: 'notice' }, "The documentation doesn't cover this. This draft promises nothing: add what you know before you use it.") : null,
      h('div', {}, h('label', { class: 'label', for: id }, 'Draft reply'), box),
      h('p', { class: 'soft' }, 'Written by AI from the documentation. Read it and edit it before you use it.'),
      h('div', { class: 'row' }, use, discard),
      status)
  }

  // ------------------------------------------------------------ the report

  async #show() {
    const tab = this.#tab
    if (tab === 'draft') return
    const panel = this.panels[tab]
    const turn = ++this.#asked
    this.#observer?.disconnect()
    let report = this.#report
    if (!report) {
      panel.replaceChildren(h('p', { class: 'empty' }, 'Loading…'))
      try {
        report = await request(this.base, `/report?days=${this.#days}`, { signal: this.#stop.signal })
      } catch (error) {
        if (turn === this.#asked) panel.replaceChildren(h('p', { class: 'problem' }, error.message,
          h('button', { type: 'button', class: 'btn', onclick: () => this.#show() }, 'Try again')))
        return
      }
      if (turn !== this.#asked) return
      this.#report = report
    }
    const made = report.demo > 0 && tab !== 'quality'
      ? h('p', { class: 'notice' }, `Includes ${count(report.demo, 'made-up example')}.`) : null
    const content = tab === 'helping' ? this.#helping(report) : tab === 'unanswered' ? this.#unanswered(report) : this.#quality(report)
    panel.replaceChildren(...[made, ...content].filter(Boolean))
  }

  #helping(report) {
    const { answers = {}, drafts = {} } = report
    const tiles = values => h('dl', { class: 'tiles' }, values.map(([name, value]) => h('div', {}, h('dt', {}, name), h('dd', {}, String(value)))))
    const group = (title, note, values) => h('section', { class: 'group' }, h('h3', {}, title), h('p', { class: 'soft' }, note), tiles(values))
    const kept = typeof drafts.kept === 'number' && (drafts.used || drafts.edited) ? percent(drafts.kept) : '–'
    const votes = (answers.helpful ?? 0) + (answers.not_helpful ?? 0)

    const pages = report.top_pages ?? []
    const most = Math.max(1, ...pages.map(p => p.count))
    const top = h('section', {}, h('h3', {}, 'Most used pages'), pages.length
      ? h('ol', { class: 'list pages' }, pages.map(page => h('li', {},
        h('a', { href: safeUrl(page.url)?.href }, page.title), h('span', { class: 'soft' }, count(page.count, 'time')),
        svg('svg', { 'aria-hidden': 'true', width: '100%', height: 5 },
          svg('rect', { width: '100%', height: 5, rx: 2.5 }), svg('rect', { width: `${page.count / most * 100}%`, height: 5, rx: 2.5 })))))
      : h('p', { class: 'soft' }, 'No answers have used a page yet.'))

    const recent = report.recent_drafts ?? []
    const list = h('section', {}, h('h3', {}, 'Recent drafts'), recent.length
      ? h('ul', { class: 'list recent' }, recent.map(q => this.#recent(q)))
      : h('p', { class: 'soft' }, 'No drafts in this period.'))

    return [
      group('Drafted replies', `${count(drafts.made ?? 0, 'draft')} in the last ${report.days} days. “Text kept” is how much of a draft stayed in the reply that was used.`, [
        ['Used as written', drafts.used ?? 0], ['Edited, then used', drafts.edited ?? 0], ['Thrown away', drafts.discarded ?? 0],
        ['Waiting', drafts.waiting ?? 0], ['Text kept', kept]]),
      group('Questions to the assistant', votes ? `${answers.helpful} of ${count(votes, 'vote')} said the answer helped.` : 'No votes yet on whether answers helped.', [
        ['Asked', answers.asked ?? 0], ['Answered', answers.answered ?? 0], ['Not covered', answers.not_covered ?? 0],
        ['Refused', answers.refused ?? 0], ['Failed', answers.failed ?? 0], ['Helpful votes', `${answers.helpful ?? 0}/${votes}`]]),
      this.#chart(report),
      h('div', { class: 'columns' }, top, list),
    ]
  }

  #recent(q) {
    const decision = q.decision ?? (q.status === 'done' && q.reply_text ? 'waiting' : q.outcome ?? q.status)
    const label = DECISIONS[decision] ?? { waiting: 'Waiting', not_covered: 'Not covered', refused: 'Refused', failed: 'Failed', working: 'Working' }[decision] ?? decision
    const block = (title, text) => h('div', {}, h('h4', {}, title), h('div', { class: 'text' }, text))
    const draft = q.reply_text ?? q.answer
    return h('li', {}, h('details', {},
      h('summary', {}, icon('chevron'), h('span', {}, q.question), h('em', { class: `tag ${decision}` }, label)),
      h('div', { class: 'detail' },
        h('p', { class: 'soft' }, [date(q.asked_at), q.decided_by && `decided by ${q.decided_by}`, q.demo && 'made-up example'].filter(Boolean).join(' · ')),
        block("Customer's message", q.question),
        h('div', { class: 'pair' },
          draft ? block('AI draft', draft) : null,
          q.decision && q.decision !== 'discarded' && q.final_text ? block('What was used', q.final_text) : null))))
  }

  #chart(report) {
    const byDay = new Map((report.by_day ?? []).map(d => [d.day, d]))
    const last = [...byDay.keys()].sort().at(-1) ?? new Date().toISOString().slice(0, 10)
    const days = Array.from({ length: report.days }, (_, k) => {
      const at = new Date(`${last}T12:00:00Z`)
      at.setUTCDate(at.getUTCDate() - (report.days - 1 - k))
      const day = at.toISOString().slice(0, 10)
      const d = byDay.get(day) ?? {}
      const answered = d.answered ?? 0, not_covered = d.not_covered ?? 0, asked = d.asked ?? 0
      return { day, asked, answered, not_covered, other: Math.max(0, asked - answered - not_covered), drafts: d.drafts ?? 0 }
    })
    const total = key => days.reduce((sum, d) => sum + d[key], 0)
    const plots = [['Questions', ['answered', 'not_covered', 'other'], 170], ['Drafts', ['drafts'], 96]].map(([title, keys, height]) =>
      ({ title, keys, height, holder: h('div', {}) }))

    const draw = width => {
      for (const { title, keys, height, holder } of plots) {
        const left = 26, bottom = 20, inner = height - bottom - 6
        const highest = Math.max(1, ...days.map(d => keys.reduce((s, k) => s + d[k], 0)))
        const step = Math.max(1, Math.ceil(highest / 4))
        const ceiling = Math.ceil(highest / step) * step
        const y = value => 6 + inner - value / ceiling * inner
        const slot = (width - left) / days.length
        const bar = Math.max(1, Math.min(22, slot * 0.68))
        const marks = []
        for (let v = 0; v <= ceiling; v += step) {
          marks.push(svg('line', { class: 'grid', x1: left, x2: width, y1: y(v), y2: y(v) }),
            svg('text', { x: left - 7, y: y(v) + 4, 'text-anchor': 'end' }, String(v)))
        }
        const every = Math.ceil(days.length / Math.max(2, Math.floor(width / 70)))
        days.forEach((d, k) => {
          const x = left + k * slot
          let from = 0
          for (const key of keys) {
            if (!d[key]) continue
            marks.push(svg('rect', { class: key, x: x + (slot - bar) / 2, y: y(from + d[key]), width: bar, height: Math.max(1, y(from) - y(from + d[key]) - (from ? 1 : 0)), rx: Math.min(2, bar / 3) }))
            from += d[key]
          }
          if ((days.length - 1 - k) % every === 0) marks.push(svg('text', { x: Math.min(x + slot / 2, width - 18), y: height - 4, 'text-anchor': 'middle' }, date(d.day)))
          const words = `${date(d.day)}: ${keys.map(key => `${d[key]} ${SERIES.find(s => s[0] === key)[1].toLowerCase()}`).join(', ')}`
          marks.push(svg('rect', { class: 'day', x, y: 6, width: slot, height: inner }, svg('title', {}, words)))
        })
        holder.replaceChildren(h('h4', {}, `${title} per day`), svg('svg', { width, height, viewBox: `0 0 ${width} ${height}`, role: 'img',
          'aria-label': `${title} per day over ${report.days} days: ${keys.map(k => `${total(k)} ${SERIES.find(s => s[0] === k)[1].toLowerCase()}`).join(', ')}. The table below has each day.` }, marks))
      }
    }

    if (!total('asked') && !total('answered') && !total('not_covered') && !total('drafts')) {
      return h('section', { class: 'chart card' }, h('h3', {}, 'By day'), h('p', { class: 'soft' }, 'No questions or drafts in this period yet.'))
    }

    const table = h('table', {},
      h('thead', {}, h('tr', {}, ['Day', 'Asked', 'Answered', 'Not covered', 'Drafts'].map(t => h('th', { scope: 'col' }, t)))),
      h('tbody', {}, [...days].reverse().map(d => h('tr', {}, [date(d.day), d.asked, d.answered, d.not_covered, d.drafts].map(v => h('td', {}, String(v)))))))
    const section = h('section', { class: 'chart card' }, h('h3', {}, 'By day'),
      h('ul', { class: 'legend' }, SERIES.map(([key, name]) => h('li', {}, h('i', { class: key }), name))),
      plots.map(p => p.holder),
      h('details', {}, h('summary', {}, 'Show as a table'), h('div', { class: 'scroll', tabindex: '0', role: 'region', 'aria-label': 'Numbers by day' }, table)))
    let drawn = 0
    this.#observer = new ResizeObserver(() => {
      const width = Math.floor(plots[0].holder.clientWidth)
      if (width && width !== drawn) draw(drawn = width)
    })
    this.#observer.observe(plots[0].holder)
    return section
  }

  #unanswered(report) {
    return [
      ...this.#waiting(report, 'unanswered', 'Questions the documentation didn’t cover',
        'Similar questions are grouped, the most asked first. Write or extend a page, then mark the group as covered.',
        'Mark as covered', 'Marked as covered.'),
      ...this.#waiting(report, 'refused', 'Refused questions',
        'These were turned away as not being about this app, and nothing was looked up. Some are meant to be. Look for ones that were fair.',
        'Dismiss', 'Dismissed.'),
    ]
  }

  // One list of questions that wait for staff: report[key], with a button that closes a group
  #waiting(report, key, title, about, action, done) {
    const groups = report[key] ?? []
    const intro = h('div', {}, h('h3', {}, title), h('p', { class: 'soft' }, about))
    const none = () => h('p', { class: 'empty' }, `Nothing is waiting from the last ${report.days} days.`)
    if (!groups.length) return [intro, none()]
    const list = h('ul', { class: 'list questions' })
    for (const group of groups) {
      const link = group.closest && safeUrl(group.closest.url)
      const problem = h('p', { role: 'status' })
      const button = h('button', { type: 'button', class: 'btn', 'aria-label': `${action}: ${group.question}` }, icon('check'), action)
      const item = h('li', {},
        h('div', {},
          h('h4', {}, group.question),
          h('p', {}, `Asked ${group.count === 1 ? 'once' : `${group.count} times`}, last on ${date(group.last_at)}`),
          group.others?.length ? h('ul', { 'aria-label': 'Other wordings' }, group.others.map(o => h('li', {}, o))) : null,
          group.closest ? h('p', {}, 'Closest page: ', h('a', { href: link?.href }, [...new Set([group.closest.article, group.closest.heading])].filter(Boolean).join(' › '))) : null,
          problem),
        button)
      button.addEventListener('click', async () => {
        button.disabled = true
        try {
          await request(this.base, '/unanswered/close', { method: 'POST', body: { ids: group.ids, by: this.staff } })
        } catch (error) {
          button.disabled = false
          problem.textContent = `That couldn't be saved. ${error.message}`
          return
        }
        report[key] = report[key].filter(g => g !== group)
        const next = (item.nextElementSibling ?? item.previousElementSibling)?.querySelector('button')
        item.remove()
        this.live.textContent = done
        if (next) next.focus()
        else { list.replaceWith(none()); this.panels.unanswered.focus() }
      })
      list.append(item)
    }
    return [intro, list]
  }

  #quality(report) {
    const evaluation = report.evaluation
    const intro = h('div', {}, h('h3', {}, 'How good the answers are'))
    if (!evaluation) return [intro, h('p', { class: 'empty' }, 'No evaluation yet. Once one has been run, its numbers show here.')]
    intro.append(h('p', { class: 'soft' }, [
      `Measured on ${count(evaluation.cases, 'test case')} on ${date(evaluation.at, { year: 'numeric', month: 'long', day: 'numeric' })}`,
      evaluation.model && `model ${evaluation.model}`, evaluation.prompt && `prompt version ${evaluation.prompt}`].filter(Boolean).join(', ') + '.'))
    const show = ({ value, unit }) => {
      if (typeof value !== 'number') return ['–', 'of']
      if (unit === 'usd') return [`$${value < 1 ? Number(value.toPrecision(2)) : value.toFixed(2)}`, 'over']
      if (unit === 'seconds') return [`${Math.round(value * 10) / 10} s`, 'over']
      if (unit === 'number') return [String(Math.round(value * 100) / 100), 'over']
      return [percent(value), 'of']
    }
    return [intro, h('ul', { class: 'numbers' }, (evaluation.numbers ?? []).map(n => {
      const [value, of] = show(n)
      return h('li', {}, h('h4', {}, String(n.name)), h('strong', {}, value),
        n.of !== undefined && n.of !== null ? h('span', { class: 'soft' }, `${of} ${count(n.of, 'case')}`) : null,
        h('p', {}, n.about))
    }))]
  }
}

if (!customElements.get('multipaas-help-desk')) customElements.define('multipaas-help-desk', MultiPaaSHelpDesk)
