// A small shop that uses the agent service. No packages, so it shows all that an app needs: start a run, answer tool calls,
// ask a person, and check the result. Made-up orders. Runs on this computer only. See README.md.
import { createHash, createHmac, randomUUID, timingSafeEqual } from 'node:crypto'
import { createServer } from 'node:http'

const { AGENTS_URL = 'http://127.0.0.1:8080', AGENTS_APP_KEY, AGENTS_PASS_KEY, AGENTS_CLIENT = 'shop', PORT = '3200' } = process.env
if (!AGENTS_APP_KEY || !AGENTS_PASS_KEY) throw new Error('AGENTS_APP_KEY and AGENTS_PASS_KEY are missing')

const ORG = 'demo-shop' // A real app takes the company and the user from its own sign-in
const USER = 'sam'
const orders = new Map([
  ['1001', { org: ORG, item: 'Blue mug', price: 24.5, reported: 'It arrived broken', refunded: 0 }],
  ['1002', { org: ORG, item: 'Tea towel', price: 12, reported: 'Nothing', refunded: 0 }],
  ['2001', { org: 'other-shop', item: 'Lamp', price: 80, reported: 'It arrived broken', refunded: 0 }],
])
const done = new Map() // Changes made, by Idempotency-Key, so that none happens twice
const refundedBy = new Map() // Which run refunded which order

// ---- The pass that comes with each tool call

function readPass(header, tool, body) {
  const [head, payload, signature] = (header ?? '').replace(/^Bearer /, '').split('.')
  if (!signature) return null
  const right = createHmac('sha256', AGENTS_PASS_KEY).update(`${head}.${payload}`).digest()
  const given = Buffer.from(signature, 'base64url')
  if (given.length !== right.length || !timingSafeEqual(given, right)) return null
  const read = (part) => JSON.parse(Buffer.from(part, 'base64url').toString())
  const pass = read(payload)
  const ok = read(head).alg === 'HS256' && pass.iss === 'agent-service' && pass.aud === AGENTS_CLIENT && pass.exp > Date.now() / 1000 &&
    pass.tool === tool && pass.body_sha256 === createHash('sha256').update(body).digest('hex')
  return ok ? pass : null
}

// ---- The tools. The company comes from the pass, never from the model

const tools = {
  find_order({ order }, { org }) {
    const found = orders.get(order)
    if (found?.org !== org) return [404, { error: 'There is no such order' }]
    const { org: _, ...shown } = found
    return [200, { order, ...shown }]
  },
  refund_order({ order, amount }, { org, run }) {
    const found = orders.get(order)
    if (found?.org !== org) return [404, { error: 'There is no such order' }]
    if (found.refunded) return [409, { error: 'It was refunded already' }]
    if (amount !== found.price) return [422, { error: `The refund has to be the full price, ${found.price}` }]
    found.refunded = amount
    refundedBy.set(run, order)
    return [200, { status: 'refunded', amount }]
  },
  // Asked before a person is. Only the shop's own facts count, not the agent's reasons
  evidence({ tool, arguments: wanted }, { org }) {
    if (tool !== 'refund_order') return [404, { error: 'There is nothing to check for this' }]
    const found = orders.get(wanted.order)
    if (found?.org !== org) return [200, { evidence: [{ check: 'The order exists', ok: false, detail: 'There is no such order.' }] }]
    return [200, { evidence: [
      { check: 'The customer reported a problem', ok: found.reported !== 'Nothing', detail: `Reported: ${found.reported}.` },
      { check: "It wasn't refunded before", ok: !found.refunded, detail: found.refunded ? 'It was refunded already.' : 'No refund in the books.' },
      { check: 'The amount is the full price', ok: wanted.amount === found.price, detail: `The price was $${found.price.toFixed(2)}.` },
    ] }]
  },
  // Asked before the agent may say "done". Looks at the shop's own data, not at what the agent said, and only at this run:
  // an earlier refund says nothing about this one
  check(_, { org, run }) {
    const found = orders.get(refundedBy.get(run))
    const confirmed = found?.org === org && found.refunded === found.price
    return [200, { confirmed, detail: confirmed ? 'The refund is in the books.' : 'The books have no refund for this request.' }]
  },
}

function useTool(name, request, body) {
  const pass = Object.hasOwn(tools, name) && readPass(request.headers.authorization, name, body)
  if (!pass) return [401, { error: 'Wrong pass' }]
  if (name === 'refund_order' && done.has(pass.key)) return done.get(pass.key)
  const answer = tools[name](JSON.parse(body).arguments, pass)
  if (name === 'refund_order' && answer[0] === 200) done.set(pass.key, answer)
  return answer
}

// ---- Asking the service

async function ask(path, body) {
  const response = await fetch(`${AGENTS_URL}${path}`, {
    method: body ? 'POST' : 'GET',
    headers: { authorization: `Bearer ${AGENTS_APP_KEY}`, 'x-org-id': ORG, 'content-type': 'application/json' },
    body: body && JSON.stringify(body),
  })
  const answer = await response.json()
  if (!response.ok) throw new Error(`${response.status}: ${answer.error}`)
  return answer
}

// ---- The page. The browser only talks to this app

const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)
const LABEL = { running: 'Working on it', waiting_for_approval: 'Needs your approval', done: 'Done', failed: 'Failed', stopped: 'Stopped' }

function page(runs) {
  const rows = [...orders].filter(([, o]) => o.org === ORG).map(([id, o]) =>
    `<tr><td>${id}</td><td>${esc(o.item)}</td><td>$${o.price.toFixed(2)}</td><td>${o.refunded ? 'Refunded' : 'Paid'}</td></tr>`).join('')
  const cards = runs.map((run) => `<article><header><b>${esc(run.message)}</b><span class="${run.status}">${run.outcome === 'handed_over' ? 'Passed to a person' : LABEL[run.status]}</span></header>
    <ol>${run.steps.filter((s) => s.kind !== 'model').map((s) => `<li>${esc(
      s.kind === 'approval' ? `${s.approved ? 'Approved' : 'Refused'} by ${s.by}` : s.kind === 'finish' ? `Finished: ${s.outcome}` : `Used ${s.tool}`)}
      <small>${esc(s.rule)}</small></li>`).join('')}</ol>
    ${run.approval ? `<form method="post" action="/decide"><p>${esc(run.approval.title)}: <code>${esc(JSON.stringify(run.approval.arguments))}</code></p>
      <ul class="facts">${run.approval.evidence.map((f) => `<li>${f.ok ? '&#10003;' : '&#10007;'} ${esc(f.check)} <small>${esc(f.detail)}</small></li>`).join('')}</ul>
      <input type="hidden" name="run" value="${esc(run.id)}"><input type="hidden" name="approval" value="${esc(run.approval.id)}">
      <button name="approve" value="yes">Approve</button> <button name="approve" value="no" class="plain">Refuse</button></form>` : ''}
    ${run.answer ? `<p class="answer">${esc(run.answer)}</p>` : ''}${run.reason ? `<p>${esc(run.reason)}</p>` : ''}
    <footer>${esc(run.model)}, ${run.model_calls} model calls, $${run.cost_usd.toFixed(5)}</footer></article>`).join('')
  return `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Demo shop</title><link rel="icon" href="data:,">${runs.some((r) => r.status === 'running') ? '<meta http-equiv="refresh" content="2">' : ''}<style>
body{font:16px/1.5 system-ui;max-width:680px;margin:0 auto;padding:24px 16px;color:#1c2430;background:#f6f7f9}
h1{margin:0}table{width:100%;border-collapse:collapse;background:#fff}td,th{text-align:left;padding:8px;border-bottom:1px solid #dde1e7}
article{background:#fff;border:1px solid #dde1e7;border-radius:10px;padding:16px;margin:16px 0}article header{display:flex;gap:12px;justify-content:space-between}
span{white-space:nowrap;font-size:14px;padding:2px 10px;border-radius:99px;background:#e6e9ee;align-self:start}.waiting_for_approval{background:#ffe3a8}.done{background:#c9efd3}.failed{background:#fbd0d0}
.facts{list-style:none;padding:0}small,footer{display:block;color:#5a6575;font-size:14px}.answer{background:#eef4ff;padding:12px;border-radius:8px}
textarea{width:100%;box-sizing:border-box;font:inherit;padding:8px}button{font:inherit;padding:8px 18px;border:0;border-radius:8px;background:#2456c7;color:#fff;cursor:pointer}.plain{background:#e6e9ee;color:#1c2430}
</style><h1>Demo shop</h1><p>Made-up orders. The support agent can look things up, but a person approves each refund.</p>
<table><tr><th>Order</th><th>Item</th><th>Price</th><th>Status</th></tr>${rows}</table>
<h2>Ask support</h2><form method="post" action="/ask"><input type="hidden" name="request" value="${randomUUID()}">
<textarea name="message" rows="2" aria-label="Message" required maxlength="2000">Order 1001 arrived broken. Can I have my money back?</textarea><button>Send</button></form>${cards}</html>`
}

createServer(async (request, response) => {
  const send = (status, body, type = 'application/json') => response.writeHead(status, { 'content-type': `${type}; charset=utf-8` }).end(body)
  try {
    const parts = []
    let size = 0
    for await (const part of request) {
      if ((size += part.length) > 65536) return send(413, '{"error":"Too long"}')
      parts.push(part)
    }
    const body = Buffer.concat(parts)
    const path = new URL(request.url, 'http://x').pathname
    if (request.method === 'POST' && path.startsWith('/agent-tools/')) {
      const [status, answer] = useTool(path.slice('/agent-tools/'.length), request, body)
      return send(status, JSON.stringify(answer))
    }
    if (request.method === 'GET' && path === '/') return send(200, page(await ask('/v1/runs')), 'text/html')
    if (request.method !== 'POST' || !['/ask', '/decide'].includes(path)) return send(404, '{"error":"Not found"}')
    if (request.headers.origin !== `http://${request.headers.host}`) return send(403, '{"error":"Wrong origin"}')
    const form = new URLSearchParams(body.toString())
    if (path === '/ask') {
      await ask('/v1/runs?wait=20', { request_id: form.get('request'), agent: 'support', user_id: USER, message: form.get('message') })
    } else {
      await ask(`/v1/runs/${encodeURIComponent(form.get('run'))}/decision?wait=20`, { approval_id: form.get('approval'), approve: form.get('approve') === 'yes', by: USER })
    }
    response.writeHead(303, { location: '/' }).end()
  } catch (error) {
    console.error(error.message)
    send(502, `Something went wrong: ${esc(error.message)}`, 'text/html')
  }
}).listen(Number(PORT), '127.0.0.1', () => console.log(`Demo shop on http://127.0.0.1:${PORT}`))
