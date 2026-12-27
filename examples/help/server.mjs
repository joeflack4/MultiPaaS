// The help pages against a made-up app: node examples/help/server.mjs, then http://localhost:3300
// Every route under /api/help is a FAKE with made-up data. Nothing here talks to a model or a database.
import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { config, pages } from './data.mjs'

const port = Number(process.env.PORT) || 3300
const here = new URL('.', import.meta.url)
const statics = new URL('../../agent_service/help/static/', here)
const questions = new Map()
const byRequest = new Map()
const sleep = ms => new Promise(done => setTimeout(done, ms))

const sections = pages.flatMap(page => page.sections.map(([anchor, heading, level, markdown], k) => ({
  id: `S${page.position}${page.slug.length}${k}`, slug: page.slug, article: page.title, heading, anchor, level, markdown,
  breadcrumb: k ? [page.title, heading] : [page.title], url: `/#help/${page.slug}/${anchor}`, score: 0.03,
})))
const source = (slug, anchor, n) => ({ ...sections.find(s => s.slug === slug && s.anchor === anchor), ...(n ? { n } : {}) })

const STOP = new Set('the and for can how what when with you get are does from about this that have your'.split(' '))
function search(words, limit = 6) {
  const wanted = words.toLowerCase().match(/[a-z0-9]{3,}/g)?.filter(w => !STOP.has(w)) ?? []
  return sections.map(s => {
    const title = `${s.article} ${s.heading}`.toLowerCase(), text = s.markdown.toLowerCase()
    return { s, score: wanted.reduce((sum, w) => sum + (title.includes(w) ? 3 : 0) + (text.includes(w) ? 1 : 0), 0) }
  }).filter(x => x.score > 0).sort((a, b) => b.score - a.score).slice(0, limit).map(x => x.s)
}

const ANSWERS = [
  [/refund|cancel|money/i, () => ({
    answer: `Yes, usually as **credit**. It depends on how early you cancel [1]:\n\n| When you cancel | You get back |\n|---|---|\n| More than 24 hours before | The whole fee |\n| 2 to 24 hours before | Half |\n| Less than 2 hours before | Nothing |\n\nA refund to your card only happens if the workshop cancels your booking [2].`,
    citations: [source('Cancelling', 'what-you-get-back', 1), source('Cancelling', 'refunds-to-your-card', 2)],
    reply: "Hi Robin,\n\nSorry to hear about your train. What you get back depends on when the booking is cancelled: the whole fee as credit more than 24 hours before, half between 2 and 24 hours before, and nothing later than that. A refund to your card is only possible if the workshop cancels the booking.\n\nIf you tell us the day and time of your slot, we can check it for you.\n\nThe Benchtop team" })],
  [/hours|open/i, () => ({
    answer: `The workshop is open every day [1]:\n\n- **Monday to Friday:** 08:00 to 22:00\n- **Saturday:** 09:00 to 18:00\n- **Sunday:** 10:00 to 16:00`,
    citations: [source('Getting-started', 'opening-hours', 1)],
    reply: "Hi,\n\nWe're open Monday to Friday 08:00 to 22:00, Saturday 09:00 to 18:00 and Sunday 10:00 to 16:00.\n\nThe Benchtop team" })],
  [/pause|leave|member|paying/i, () => ({
    answer: `You can pause for up to 3 months under **Account**, then **Membership** [1]. If you leave instead, the next payment stops and the time you paid for stays yours [1].`,
    citations: [source('Memberships', 'pause-or-leave', 1)],
    reply: "Hi,\n\nYes: you can pause your membership for up to 3 months. Open Account, then Membership.\n\nHave a good summer,\nThe Benchtop team" })],
  [/./, () => ({
    answer: `To book a bench [1]:\n\n1. Open **Book**.\n2. Pick a day and a bench type.\n3. Choose a free slot and **Confirm**.\n\nYou need a [safety induction](/#help/Inductions) first [2]. The [full opening hours](/#help/Getting-started/opening-hours) are in the guide.`,
    citations: [source('Booking', 'book-a-bench', 1), source('Inductions', 'book-an-induction', 2)],
    reply: "Hi,\n\nTo book a bench, open Book, pick a day and a bench type, then choose a free slot and Confirm. You'll need a safety induction first.\n\nThe Benchtop team" })],
]

function make({ question, kind }) {
  const q = { id: randomUUID(), kind, status: 'done', outcome: kind === 'reply' ? 'drafted' : 'answered', question, answer: '', citations: [], closest: [],
    reply_text: null, helpful: null, decision: null, final_text: null, decided_by: null, asked_at: new Date().toISOString(), demo: false }
  const closest = () => {
    const found = search(question, 3)
    return found.length ? found : [source('Cancelling', 'refunds-to-your-card'), source('Booking', 'book-a-bench'), source('Memberships', 'plans')]
  }
  if (/moon/i.test(question)) {
    Object.assign(q, { outcome: 'not_covered', closest: closest() })
    if (kind === 'reply') q.reply_text = "Hello,\n\nThank you for your message. I don't want to guess about this, so I'm checking it and will come back to you.\n\nThe Benchtop team"
  } else if (/poem/i.test(question)) {
    Object.assign(q, { outcome: 'refused', answer: 'I can only help with questions about Benchtop.' })
  } else if (/break/i.test(question)) {
    Object.assign(q, { status: 'failed', outcome: null, closest: closest() })
  } else {
    const found = ANSWERS.find(([pattern]) => pattern.test(question))[1]()
    Object.assign(q, { answer: found.answer, citations: found.citations })
    if (kind === 'reply') q.reply_text = `${found.reply}\n\nRead more:\n- ${found.citations.map(c => `https://benchtop.example${c.url}`).join('\n- ')}`
  }
  return q
}

// ------------------------------------------------------------ the report

const day = back => new Date(Date.now() - back * 86400000).toISOString().slice(0, 10)
const ago = hours => new Date(Date.now() - hours * 3600000).toISOString()
const byDay = Array.from({ length: 90 }, (_, k) => {
  const back = 89 - k
  const asked = Math.max(0, Math.round(7 + 4 * Math.sin(back / 2.3) + (back % 7 < 2 ? -4 : 1)))
  const notCovered = Math.min(asked, (back * 5) % 3)
  return { day: day(back), asked, answered: Math.max(0, asked - notCovered - (back % 11 === 0 ? 1 : 0)), not_covered: notCovered, drafts: (back * 7) % 5 }
})
const past = (question, reply, decision, final, hours) => ({ ...make({ question, kind: 'reply' }), reply_text: reply, decision, final_text: final,
  decided_by: decision ? 'Sam Okafor' : null, asked_at: ago(hours), demo: true })
const drafts = [
  past('Do you have a lathe I can use?', 'Hi,\n\nWe have metal and wood benches. I will check about a lathe.\n\nThe Benchtop team', null, null, 3),
  past('Can I bring a friend along?', 'Hi,\n\nA friend can join with a day pass.\n\nThe Benchtop team', 'edited', 'Hi Ana,\n\nYour friend is welcome with a day pass, after their induction.\n\nSee you soon,\nSam', 26),
  past('Where do I park?', 'Hi,\n\nI am checking this for you.\n\nThe Benchtop team', 'discarded', null, 50),
  past('When are you open on Sunday?', 'Hi,\n\nOn Sunday we are open 10:00 to 16:00.\n\nThe Benchtop team', 'used', 'Hi,\n\nOn Sunday we are open 10:00 to 16:00.\n\nThe Benchtop team', 75),
]
let unanswered = [
  { question: 'Can I rent a locker for my tools?', count: 7, others: ['Is there storage for members?', 'Where can I leave my half-built chair?'], last_at: ago(5), ids: ['u1', 'u2'], closest: source('Memberships', 'plans') },
  { question: 'Is there parking?', count: 3, others: ['Where do I leave the car?'], last_at: ago(30), ids: ['u3'], closest: source('Getting-started', 'opening-hours') },
  { question: 'Do you sell timber?', count: 1, others: [], last_at: ago(100), ids: ['u4'], closest: source('Safety', 'the-rules') },
]
const evaluation = { at: ago(48), cases: 40, model: 'demo-model-large', prompt: '2', numbers: [
  { name: 'Right page in the first 6', value: 0.95, of: 32, about: 'Hit@6 of the search. The model gets these 6.', unit: 'share' },
  { name: 'Answered', value: 0.97, of: 32, about: 'Questions that the documentation covers, and that got an answer.', unit: 'share' },
  { name: "Admitted it isn't covered", value: 0.875, of: 8, about: "Questions that the documentation doesn't answer, and that were told so.", unit: 'share' },
  { name: 'Answers sent back', value: 2, of: 40, about: 'Answers that the service refused because of what they cited.', unit: 'number' },
  { name: 'Cost', value: 0.0184, of: 40, about: 'All answers and the judging together.', unit: 'usd' },
  { name: 'Median time', value: 2.1, of: 40, about: 'For one answer.', unit: 'seconds' },
] }

function report(days) {
  const rows = byDay.slice(-days)
  const sum = key => rows.reduce((total, r) => total + r[key], 0)
  const made = drafts.filter(d => !d.demo)
  const of = decision => made.filter(d => (d.decision ?? 'waiting') === decision).length
  const made7 = sum('drafts') + made.length
  const used = Math.round(made7 * 0.42) + of('used'), edited = Math.round(made7 * 0.33) + of('edited'), discarded = Math.round(made7 * 0.12) + of('discarded')
  return { days, demo: 12,
    answers: { asked: sum('asked'), answered: sum('answered'), not_covered: sum('not_covered'), refused: Math.max(0, sum('asked') - sum('answered') - sum('not_covered')), failed: 0,
      helpful: Math.round(sum('answered') * 0.31), not_helpful: Math.round(sum('answered') * 0.05) },
    drafts: { made: made7, used, edited, discarded, waiting: Math.max(0, made7 - used - edited - discarded), kept: 0.87 },
    by_day: rows, unanswered,
    top_pages: [['Cancelling and refunds', 'Cancelling', 41], ['Booking a bench', 'Booking', 33], ['Memberships', 'Memberships', 18], ['Safety inductions', 'Inductions', 9]]
      .map(([title, slug, count]) => ({ title, url: `/#help/${slug}`, count: Math.max(1, Math.round(count * days / 30)) })),
    recent_drafts: drafts.slice(0, 6), evaluation }
}

// ------------------------------------------------------------ the routes

const summaryOf = page => ({ slug: page.slug, title: page.title, url: `/#help/${page.slug}`, parent: page.parent, position: page.position, summary: page.summary })
const order = ['Getting-started', 'Booking', 'Cancelling', 'Memberships', 'Safety', 'Inductions'].map(slug => pages.find(p => p.slug === slug))

function article(page) {
  const at = order.indexOf(page)
  const near = p => p ? { slug: p.slug, title: p.title, url: `/#help/${p.slug}` } : null
  const linked = sections.filter(s => s.slug !== page.slug && s.markdown.includes(`/#help/${page.slug}`))
    .map(s => ({ slug: s.slug, title: s.article, heading: s.heading, url: s.url }))
  return { ...summaryOf(page), sections: sections.filter(s => s.slug === page.slug).map(({ anchor, heading, level, breadcrumb, markdown, url }) => ({ anchor, heading, level, breadcrumb, markdown, url })),
    linked_from: linked, previous: near(order[at - 1]), next: near(order[at + 1]) }
}

async function body(request) {
  let text = ''
  for await (const chunk of request) {
    text += chunk
    if (text.length > 100_000) throw new Error('too big')
  }
  return JSON.parse(text || '{}')
}

async function settle(entry, wait) {
  const until = Date.now() + Math.min(25, wait) * 1000
  while (Date.now() < Math.min(until, entry.ready)) await sleep(100)
  return Date.now() >= entry.ready ? entry.question : { ...entry.question, status: 'working', outcome: null, answer: null, reply_text: null, citations: [], closest: [] }
}

async function api(request, url) {
  const path = url.pathname.slice('/api/help'.length)
  const wait = Number(url.searchParams.get('wait')) || 0
  let match
  if (path === '/config') return [200, config]
  if (path === '/search') return [200, { results: search(url.searchParams.get('q') ?? '', Number(url.searchParams.get('limit')) || 6) }]
  if (path === '/articles') return [200, { articles: pages.map(summaryOf) }]
  if ((match = /^\/articles\/([^/]+)$/.exec(path))) {
    const page = pages.find(p => p.slug === decodeURIComponent(match[1]))
    return page ? [200, article(page)] : [404, { error: 'No such page' }]
  }
  if (path === '/report') return [200, report(Math.min(90, Math.max(1, Number(url.searchParams.get('days')) || 30)))]
  if (path === '/unanswered/close' && request.method === 'POST') {
    const { ids = [] } = await body(request)
    unanswered = unanswered.filter(g => !g.ids.some(id => ids.includes(id)))
    return [200, { closed: ids.length }]
  }
  if (path === '/questions' && request.method === 'POST') {
    const asked = await body(request)
    const text = String(asked.question ?? '')
    if (/busy/i.test(text)) return [429, { error: 'Too many questions' }]
    let entry = byRequest.get(asked.request_id)
    if (!entry) {
      const delay = /forever/i.test(text) ? 1e12 : /slow/i.test(text) ? 9000 : 900
      entry = { question: make({ question: text, kind: asked.kind === 'reply' ? 'reply' : 'answer' }), ready: Date.now() + delay }
      byRequest.set(asked.request_id, entry)
      questions.set(entry.question.id, entry)
      if (entry.question.kind === 'reply') drafts.unshift(entry.question)
    }
    // "slow" comes back unfinished at once, so that the page has to ask again.
    return [200, await settle(entry, /slow|forever/i.test(text) ? 0 : wait)]
  }
  if ((match = /^\/questions\/([^/]+)(\/rating|\/decision)?$/.exec(path))) {
    const entry = questions.get(match[1])
    if (!entry) return [404, { error: 'No such question' }]
    if (!match[2]) return [200, await settle(entry, wait)]
    const sent = await body(request)
    if (match[2] === '/rating') entry.question.helpful = Boolean(sent.helpful)
    else Object.assign(entry.question, { decision: sent.decision === 'used' && sent.text !== entry.question.reply_text ? 'edited' : sent.decision, final_text: sent.text, decided_by: sent.by })
    return [200, entry.question]
  }
  return [404, { error: 'Not found' }]
}

const TYPES = { html: 'text/html', js: 'text/javascript', css: 'text/css', svg: 'image/svg+xml' }
const files = {
  '/': 'public/index.html', '/members': 'public/index.html', '/demo.css': 'public/demo.css', '/demo.js': 'public/demo.js',
  '/images/floor-plan.svg': 'public/floor-plan.svg',
}

createServer(async (request, response) => {
  const url = new URL(request.url, 'http://localhost')
  response.setHeader('Content-Security-Policy', "default-src 'self'; style-src 'self'")
  response.setHeader('X-Content-Type-Options', 'nosniff')
  response.setHeader('Cache-Control', 'no-store')
  try {
    const script = /^\/api\/help\/static\/(widget|desk|pages|markdown)\.js$/.exec(url.pathname)
    const file = script ? new URL(`${script[1]}.js`, statics) : files[url.pathname] && new URL(files[url.pathname], here)
    if (file) {
      const content = await readFile(file)
      response.writeHead(200, { 'Content-Type': `${TYPES[file.pathname.split('.').pop()]}; charset=utf-8` })
      return response.end(content)
    }
    const [status, data] = url.pathname.startsWith('/api/help/') ? await api(request, url) : [404, { error: 'Not found' }]
    response.writeHead(status, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify(data))
  } catch (error) {
    console.error(error)
    if (!response.headersSent) response.writeHead(500, { 'Content-Type': 'application/json' })
    response.end(JSON.stringify({ error: 'The demo server failed' }))
  }
}).listen(port, '127.0.0.1', () => console.log(`Help demo on http://localhost:${port} (made-up data)`))
