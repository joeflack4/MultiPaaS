import assert from 'node:assert/strict'
import { createServer, type IncomingHttpHeaders, type OutgoingHttpHeaders } from 'node:http'
import { test, type TestContext } from 'node:test'
import { inspect } from 'node:util'
import { Client, ConflictError, InvalidError, KeyError, NoAnswerError, NotFoundError, ServiceError, TooManyError } from 'multipaas'
import { APP_KEY, freePort, listening } from './helpers.ts'

const ID = 'a'.repeat(32)
const RUN = { id: ID, client: 'shop', org_id: 'o', user_id: 'sam', request_id: 'r1', agent: 'support', agent_version: '1', model: 'mock', message: 'Hi',
  status: 'done', reason: null, outcome: 'done', answer: 'Yes', confirmed: true, refused_claims: 0, approval: null, steps: [], model_calls: 1, tokens_in: 1,
  tokens_out: 1, cost_usd: 0, created_at: '2026-01-01', updated_at: '2026-01-01', ended_at: '2026-01-01' }
const APPROVAL = { id: 'p', tool: 'refund_order', title: 'Refund an order', arguments: { order: '1' }, evidence: [{ check: 'It exists', ok: true, detail: 'Yes' }] }
const WAITING = { ...RUN, status: 'waiting_for_approval', outcome: null, answer: null, confirmed: null, ended_at: null, approval: APPROVAL }

interface Seen {
  method: string | undefined
  path: string | undefined
  headers: IncomingHttpHeaders
  body: unknown
}
/** A status, what is sent, and headers. Without a status, the connection breaks. */
type Sent = [number, unknown?, OutgoingHttpHeaders?]

/** A stand-in for the service, which answers each request with `answer(request)`. */
async function fake(t: TestContext, answer: (n: number) => Sent): Promise<{ seen: Seen[]; client: Client }> {
  const seen: Seen[] = []
  const server = createServer(async (request, response) => {
    let body = ''
    for await (const part of request) body += part
    seen.push({ method: request.method, path: request.url, headers: request.headers, body: body && (JSON.parse(body) as unknown) })
    const [status, sent, headers] = answer(seen.length)
    if (!status) return void request.socket.destroy()
    response.writeHead(status, headers).end(typeof sent === 'string' ? sent : JSON.stringify(sent))
  })
  t.after(() => server.close())
  return { seen, client: new Client({ url: await listening(server), appKey: APP_KEY }) }
}

const START = { requestId: 'r1', agent: 'support', userId: 'sam', message: 'Hi' }

test('what is sent, and what comes back', async (t) => {
  const { seen, client } = await fake(t, (n) => [200, n === 3 ? [RUN] : RUN])
  const run = await client.start('o', { ...START, wait: 5, history: [{ role: 'assistant', content: 'x' }], tools: { refund_order: 'off' } })
  assert.deepEqual(run.tools, {}) // An older service sends none
  assert.deepEqual([run.orgId, run.requestId, run.costUsd, 'org_id' in run], ['o', 'r1', 0, false])
  await client.get('o', ID, { wait: 2 })
  assert.equal((await client.recent('o', { limit: 3 }))[0]?.orgId, 'o')
  await client.decide('o', ID, { approvalId: 'p', approve: false, by: 'sam' })
  await client.stop('o', ID, { by: 'sam' })
  assert.deepEqual(seen.map((s) => `${s.method} ${s.path}`), ['POST /v1/runs?wait=5', `GET /v1/runs/${ID}?wait=2`, 'GET /v1/runs?limit=3',
    `POST /v1/runs/${ID}/decision`, `POST /v1/runs/${ID}/stop`])
  assert.deepEqual(seen[0]?.body, { request_id: 'r1', agent: 'support', user_id: 'sam', message: 'Hi', history: [{ role: 'assistant', content: 'x' }],
    tools: { refund_order: 'off' } })
  assert.deepEqual(seen[3]?.body, { approval_id: 'p', approve: false, by: 'sam' })
  assert.equal(seen[0]?.headers.authorization, `Bearer ${APP_KEY}`)
  assert.equal(seen[0]?.headers['x-org-id'], 'o')
})

test('the run says which tools are stricter', async (t) => {
  const { seen, client } = await fake(t, () => [200, { ...RUN, tools: { refund_order: 'ask' } }])
  assert.deepEqual((await client.start('o', START)).tools, { refund_order: 'ask' })
  assert.ok(!('tools' in (seen[0]?.body as object)))
})

test('a run that waits has its approval, and one that ended has its end', async (t) => {
  const { client } = await fake(t, (n) => [200, n === 1 ? WAITING : { ...RUN, text_deleted_at: '2026-02-01', answer: null, user_id: '', message: '' }])
  const waiting = await client.get('o', ID)
  assert.ok(waiting.status === 'waiting_for_approval')
  assert.deepEqual(waiting.approval, APPROVAL)
  const deleted = await client.get('o', ID)
  assert.ok(deleted.status === 'done')
  assert.deepEqual([deleted.answer, deleted.textDeletedAt, deleted.outcome], [null, '2026-02-01', 'done'])
})

test('just after a decision, a run can work and still show what was decided', async (t) => {
  const { client } = await fake(t, () => [200, { ...WAITING, status: 'running' }])
  assert.equal((await client.get('o', ID)).approval?.id, 'p')
})

test('what is not a run is refused, by the name of the field and never its text', async (t) => {
  const wrong: [object, RegExp][] = [
    [{ ...WAITING, approval: null }, /approval/],
    [{ ...WAITING, approval: { ...APPROVAL, evidence: [{ check: 'x', ok: 'secret words' }] } }, /evidence\.ok/],
    [{ ...RUN, outcome: null }, /run\.outcome/],
    [{ ...RUN, ended_at: null }, /run\.ended_at/],
    [{ ...RUN, status: 'secret words' }, /run\.status/],
    [{ ...RUN, cost_usd: 'secret words' }, /run\.cost_usd/],
    [{ ...RUN, tools: { refund_order: 'on' } }, /run\.tools/],
    [{ ...RUN, steps: null }, /run\.steps/],
    [{ ...RUN, steps: [{ n: 1 }] }, /steps\.at/],
  ]
  const { client } = await fake(t, (n) => [200, wrong[n - 1]![0]])
  for (const [, field] of wrong) {
    await assert.rejects(client.get('o', ID), (error: unknown) =>
      error instanceof ServiceError && error.status === 200 && field.test(error.message) && !error.message.includes('secret'), String(field))
  }
})

test('steps have types, and one that is odd hides nothing', async (t) => {
  const at = '2026-01-01'
  const odd = { n: 6, at, kind: 'tool', tool: 'x' }, newer = { n: 7, at, kind: 'telepathy', far: true }
  const steps = [
    { n: 1, at, kind: 'model', tokens_in: 3, tokens_out: 4, cost_usd: 0.1 }, // From before the model and time were kept
    { n: 2, at, kind: 'tool', tool: 'find', arguments: { order_id: 1 }, rule: 'Allowed: it only reads', refused: false, result: { a_b: 1 }, ms: 5, app_status: 422 },
    { n: 3, at, kind: 'approval', tool: 'refund', arguments: {}, evidence: [], approved: true, by: 'sam', waited_s: 9, rule: 'x' },
    { n: 4, at, kind: 'finish', outcome: 'done', refused: true, rule: 'Refused', detail: 'why' },
    { n: 5, at, kind: 'scope', belongs: null, cost_usd: 0, ms: 1, rule: 'Not checked' },
    odd, newer,
  ]
  const { client } = await fake(t, () => [200, { ...RUN, steps }])
  assert.deepEqual((await client.get('o', ID)).steps, [
    { n: 1, at, kind: 'model', model: null, backup: null, tokensIn: 3, tokensOut: 4, costUsd: 0.1, text: null, ms: null },
    { n: 2, at, kind: 'tool', tool: 'find', arguments: { order_id: 1 }, rule: 'Allowed: it only reads', refused: false, result: { a_b: 1 }, evidence: [],
      appStatus: 422, ms: 5 },
    { n: 3, at, kind: 'approval', tool: 'refund', arguments: {}, evidence: [], approved: true, rule: 'x', by: 'sam', waitedSeconds: 9 },
    { n: 4, at, kind: 'finish', outcome: 'done', rule: 'Refused', refused: true, detail: 'why' },
    { n: 5, at, kind: 'scope', belongs: null, rule: 'Not checked', costUsd: 0, ms: 1 },
    { n: 6, at, kind: 'other', sent: odd },
    { n: 7, at, kind: 'other', sent: newer },
  ])
})

test('only a real boolean approves or refuses, and nothing else is sent', async (t) => {
  const { seen, client } = await fake(t, () => [200, RUN])
  for (const approve of ['yes', 'false', 1, 0, null, undefined, new Boolean(true)]) {
    await assert.rejects(client.decide('o', ID, { approvalId: 'p', approve: approve as boolean, by: 'sam' }), TypeError, String(approve))
  }
  assert.equal(seen.length, 0)
})

test('each status has its error, without the key', async (t) => {
  const kinds: [number, typeof ServiceError][] = [[401, KeyError], [404, NotFoundError], [409, ConflictError], [422, InvalidError], [429, TooManyError], [500, ServiceError]]
  const { client } = await fake(t, (n) => [kinds[n - 1]![0], { error: 'why', fields: ['body.agent: missing'] }])
  for (const [status, Kind] of kinds) {
    const error = await client.get('o', ID).catch((e: unknown) => e)
    assert.ok(error instanceof Kind, `${status}`)
    assert.equal(error.status, status)
    assert.doesNotMatch(inspect(error, { depth: 9 }), new RegExp(APP_KEY))
  }
})

test('start tries once more, with the same request id', async (t) => {
  const { seen, client } = await fake(t, (n) => (n === 1 ? [0] : [200, RUN]))
  assert.equal((await client.start('o', START)).id, ID)
  assert.equal(seen.length, 2)
  assert.deepEqual(seen[0]?.body, seen[1]?.body)
})

test('nothing else is tried again', async (t) => {
  const { seen, client } = await fake(t, () => [0])
  await assert.rejects(client.decide('o', ID, { approvalId: 'p', approve: true, by: 'sam' }), NoAnswerError)
  await assert.rejects(client.stop('o', ID, { by: 'sam' }), NoAnswerError)
  assert.equal(seen.length, 2)
})

test('no redirects, and no surprises in an answer', async (t) => {
  const other = await fake(t, () => [200, RUN])
  const { client } = await fake(t, (n) => (n === 1 ? [307, '', { location: `${other.client.url}/v1/runs` }] : [200, 'not JSON']))
  await assert.rejects(client.get('o', ID), { status: 307 })
  await assert.rejects(client.get('o', ID), ServiceError)
  const odd = await fake(t, (n) => [200, n === 1 ? { ok: true } : RUN])
  await assert.rejects(odd.client.get('o', ID), ServiceError)
  await assert.rejects(odd.client.recent('o'), ServiceError)
  assert.equal(other.seen.length, 0)
})

test('no connection', async () => {
  const client = new Client({ url: `http://127.0.0.1:${await freePort()}`, appKey: APP_KEY })
  await assert.rejects(client.get('o', ID), (error: unknown) => error instanceof NoAnswerError && /ECONNREFUSED/.test(error.message))
})

test('https except on this computer, and the key stays hidden', () => {
  for (const url of ['http://agents.example', 'http://127.0.0.1.example', 'ftp://localhost', 'https://u:p@agents.example', 'https://a.example?x=1', 'agents']) {
    assert.throws(() => new Client({ url, appKey: APP_KEY }), TypeError, url)
  }
  for (const url of ['https://agents.example/', 'http://localhost:1', 'http://[::1]:1']) new Client({ url, appKey: APP_KEY })
  const client = new Client({ url: 'https://agents.example/base/', appKey: APP_KEY })
  assert.equal(client.url, 'https://agents.example/base')
  assert.doesNotMatch(inspect(client, { depth: 9, showHidden: true }) + JSON.stringify(client), new RegExp(APP_KEY))
  // fetch would repeat a key with a line break in its error
  assert.throws(() => new Client({ url: 'https://a.example', appKey: `${APP_KEY}\n` }), (error: Error) => !error.message.includes(APP_KEY))
})

test('an id cannot point the request elsewhere', async (t) => {
  const { seen, client } = await fake(t, () => [200, RUN])
  for (const id of ['..', '../../api/health', `${ID}/stop`, '']) await assert.rejects(client.get('o', id), NotFoundError)
  for (const org of ['o\r\nx: y', '', undefined, null, ['o']]) await assert.rejects(client.get(org as string, ID), TypeError)
  assert.equal(seen.length, 0)
})

test('deleting one user\'s runs, or all', async (t) => {
  const { seen, client } = await fake(t, () => [200, { deleted: 3 }])
  assert.equal(await client.deleteRuns('o', { userId: 'sam' }), 3)
  assert.equal(await client.deleteRuns('o', { all: true }), 3)
  assert.deepEqual(seen.map((s) => [s.method, s.path, s.headers['x-org-id'], s.body]), [
    ['POST', '/v1/runs/delete', 'o', { user_id: 'sam' }], ['POST', '/v1/runs/delete', 'o', { all: true }]])
})

test('a missing user never deletes everybody\'s runs', async (t) => {
  const { seen, client } = await fake(t, () => [200, { deleted: 3 }])
  for (const whose of [{}, { userId: undefined }, { userId: null }, { userId: 'sam', all: true }, { userId: 'sam', all: false }, { all: 1 }, { all: 'yes' }, { all: false }]) {
    await assert.rejects(client.deleteRuns('o', whose as unknown as { all: true }), TypeError, JSON.stringify(whose))
  }
  for (const org of [undefined, null, '']) await assert.rejects(client.deleteRuns(org as unknown as string, { all: true }), TypeError)
  assert.equal(seen.length, 0)
})

test('a deletion isn\'t tried again, and says how many', async (t) => {
  const { seen, client } = await fake(t, (n) => (n === 1 ? [0] : [200, {}]))
  await assert.rejects(client.deleteRuns('o', { all: true }), NoAnswerError)
  await assert.rejects(client.deleteRuns('o', { all: true }), ServiceError)
  assert.equal(seen.length, 2)
})

test('a link into the dashboard, for no company', async (t) => {
  const link = { url: 'https://agents.example/dashboard/#enter=x', seconds: 60 }
  const { seen, client } = await fake(t, (n) => (n === 3 ? [404, { error: 'off' }] : [200, n === 1 ? link : { seconds: 60 }]))
  const person = { userId: 'sam', role: 'viewer' } as const
  assert.deepEqual(await client.dashboardLink(person), link)
  await assert.rejects(client.dashboardLink(person), (error: unknown) => error instanceof ServiceError && error.status === 200)
  await assert.rejects(client.dashboardLink(person), NotFoundError)
  assert.deepEqual([seen[0]?.path, seen[0]?.body, seen[0]?.headers['x-org-id']], ['/v1/dashboard-links', { user_id: 'sam', role: 'viewer' }, undefined])
})

test('checking alerts', async (t) => {
  const alert = { id: 'waiting', level: 'warning', title: 'T', says: 'S' }, unsent = { ...alert, why: 'http_500', tries: 2 }
  const { seen, client } = await fake(t, (n) => [200, n === 1 ? { found: [alert], sent: [], not_sent: [unsent] } : { found: [alert] }])
  assert.deepEqual(await client.checkAlerts(), { found: [alert], sent: [], notSent: [unsent] })
  await assert.rejects(client.checkAlerts(), ServiceError)
  assert.deepEqual([seen[0]?.path, seen[0]?.body, seen[0]?.headers['content-length'], seen[0]?.headers['x-org-id']], ['/v1/alerts/check', '', '0', undefined])
})
