import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { inspect } from 'node:util'
import { Client, ConflictError, InvalidError, KeyError, NoAnswerError, NotFoundError, ServiceError, TooManyError } from '../dist/index.js'
import { APP_KEY, freePort, listening } from './helpers.mjs'

const ID = 'a'.repeat(32)
const RUN = { id: ID, org_id: 'o', request_id: 'r1', cost_usd: 0, status: 'done', steps: [] }

/** A stand-in for the service, which answers each request with `answer(request)`. */
async function fake(t, answer) {
  const seen = []
  const server = createServer(async (request, response) => {
    let body = ''
    for await (const part of request) body += part
    seen.push({ method: request.method, path: request.url, headers: request.headers, body: body && JSON.parse(body) })
    const [status, sent, headers] = answer(seen.length)
    if (!status) return request.socket.destroy()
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
  assert.equal((await client.recent('o', { limit: 3 }))[0].orgId, 'o')
  await client.decide('o', ID, { approvalId: 'p', approve: false, by: 'sam' })
  await client.stop('o', ID, { by: 'sam' })
  assert.deepEqual(seen.map((s) => `${s.method} ${s.path}`), ['POST /v1/runs?wait=5', `GET /v1/runs/${ID}?wait=2`, 'GET /v1/runs?limit=3',
    `POST /v1/runs/${ID}/decision`, `POST /v1/runs/${ID}/stop`])
  assert.deepEqual(seen[0].body, { request_id: 'r1', agent: 'support', user_id: 'sam', message: 'Hi', history: [{ role: 'assistant', content: 'x' }],
    tools: { refund_order: 'off' } })
  assert.deepEqual(seen[3].body, { approval_id: 'p', approve: false, by: 'sam' })
  assert.equal(seen[0].headers.authorization, `Bearer ${APP_KEY}`)
  assert.equal(seen[0].headers['x-org-id'], 'o')
})

test('the run says which tools are stricter', async (t) => {
  const { seen, client } = await fake(t, () => [200, { ...RUN, tools: { refund_order: 'ask' } }])
  assert.deepEqual((await client.start('o', START)).tools, { refund_order: 'ask' })
  assert.ok(!('tools' in seen[0].body))
})

test('only a real boolean approves or refuses, and nothing else is sent', async (t) => {
  const { seen, client } = await fake(t, () => [200, RUN])
  for (const approve of ['yes', 'false', 1, 0, null, undefined, new Boolean(true)]) {
    await assert.rejects(client.decide('o', ID, { approvalId: 'p', approve, by: 'sam' }), TypeError, String(approve))
  }
  assert.equal(seen.length, 0)
})

test('each status has its error, without the key', async (t) => {
  const kinds = [[401, KeyError], [404, NotFoundError], [409, ConflictError], [422, InvalidError], [429, TooManyError], [500, ServiceError]]
  const { client } = await fake(t, (n) => [kinds[n - 1][0], { error: 'why', fields: ['body.agent: missing'] }])
  for (const [status, Kind] of kinds) {
    const error = await client.get('o', ID).catch((e) => e)
    assert.ok(error instanceof Kind, `${status}`)
    assert.equal(error.status, status)
    assert.doesNotMatch(inspect(error, { depth: 9 }), new RegExp(APP_KEY))
  }
})

test('start tries once more, with the same request id', async (t) => {
  const { seen, client } = await fake(t, (n) => (n === 1 ? [0] : [200, RUN]))
  assert.equal((await client.start('o', START)).id, ID)
  assert.equal(seen.length, 2)
  assert.deepEqual(seen[0].body, seen[1].body)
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
  await assert.rejects(client.get('o', ID), (error) => error.status === 307)
  await assert.rejects(client.get('o', ID), ServiceError)
  const odd = await fake(t, (n) => [200, n === 1 ? { ok: true } : RUN])
  await assert.rejects(odd.client.get('o', ID), ServiceError)
  await assert.rejects(odd.client.recent('o'), ServiceError)
  assert.equal(other.seen.length, 0)
})

test('no connection', async () => {
  const client = new Client({ url: `http://127.0.0.1:${await freePort()}`, appKey: APP_KEY })
  await assert.rejects(client.get('o', ID), (error) => error instanceof NoAnswerError && /ECONNREFUSED/.test(error.message))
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
  assert.throws(() => new Client({ url: 'https://a.example', appKey: `${APP_KEY}\n` }), (error) => !error.message.includes(APP_KEY))
})

test('an id cannot point the request elsewhere', async (t) => {
  const { seen, client } = await fake(t, () => [200, RUN])
  for (const id of ['..', '../../api/health', `${ID}/stop`, '']) await assert.rejects(client.get('o', id), NotFoundError)
  for (const org of ['o\r\nx: y', '', undefined, null, ['o']]) await assert.rejects(client.get(org, ID), TypeError)
  assert.equal(seen.length, 0)
})
