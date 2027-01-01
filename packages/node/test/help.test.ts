// The help assistant: what an app passes on, and above all what it doesn't.
import assert from 'node:assert/strict'
import { createServer, type IncomingHttpHeaders, type OutgoingHttpHeaders } from 'node:http'
import { test, type TestContext } from 'node:test'
import { Client, ServiceError, type HelpAnswer, type HelpRequest } from 'multipaas'
import { APP_KEY, freePort, listening } from './helpers.ts'

const ID = 'a'.repeat(32)
interface Seen { request: string; headers: IncomingHttpHeaders; body: unknown }

async function fake(t: TestContext, answer: (n: number) => [number, unknown, OutgoingHttpHeaders?] = () => [200, { ok: true }]): Promise<{ seen: Seen[]; client: Client }> {
  const seen: Seen[] = []
  const server = createServer(async (request, response) => {
    let body = ''
    for await (const part of request) body += part
    seen.push({ request: `${request.method} ${request.url}`, headers: request.headers, body: body ? JSON.parse(body) as unknown : null })
    const [status, sent, headers] = answer(seen.length)
    response.writeHead(status, headers).end(typeof sent === 'string' ? sent : JSON.stringify(sent))
  })
  t.after(() => server.close())
  return { seen, client: new Client({ url: await listening(server), appKey: APP_KEY }) }
}

const use = (client: Client, method: string, url: string, sent?: unknown, who: Partial<HelpRequest> = {}): Promise<HelpAnswer> =>
  client.help.handle({ method, url, body: sent === undefined || sent instanceof Uint8Array ? sent : Buffer.from(JSON.stringify(sent)), org: 'o', user: 'u1', staff: false, ...who })
const words = (answer: HelpAnswer): string => new TextDecoder().decode(answer.body)

const QUESTION = { request_id: 'r', question: 'How?', kind: 'answer', history: [], user_id: 'boss', demo: true, by: 'boss', newer: 1 }
const { user_id: _, demo: __, by: ___, newer: ____, ...ASKED } = QUESTION

test('what is passed on for everybody', async (t) => {
  const { seen, client } = await fake(t)
  const cases: [string, string, unknown, string, unknown][] = [
    ['GET', '/config', undefined, '/config', null],
    ['GET', '/static/widget.js', undefined, '/static/widget.js', null],
    ['GET', '/search?q=a%26b&limit=8&mode=words&user_id=boss', undefined, '/search?q=a%26b&limit=8&mode=words', null],
    ['GET', '/articles', undefined, '/articles', null],
    ['GET', '/articles/', undefined, '/articles', null],
    ['GET', '/articles/Farming%20%26%20more%2Fa%3Fb%23%C3%A9', undefined, '/articles/Farming%20%26%20more/a%3Fb%23%C3%A9', null],
    ['GET', '/articles/%2Fdocs%2Fa%2F%2Fb%2F', undefined, '/articles//docs/a//b/', null], // A page's slug may have slashes anywhere
    ['GET', `/questions/${ID}?wait=0.1234567`, undefined, `/questions/${ID}?wait=0.1234567`, null],
    ['POST', '/questions?wait=25', QUESTION, '/questions?wait=25', { ...ASKED, user_id: 'u1' }],
    ['GET', `/questions/${ID}?wait=5`, undefined, `/questions/${ID}?wait=5`, null],
    ['POST', `/questions/${ID}/rating`, { helpful: true, user_id: 'boss' }, `/questions/${ID}/rating`, { helpful: true }],
  ]
  for (const [method, url, body, target, passed] of cases) {
    const answer = await use(client, method, url, body)
    assert.deepEqual([answer.status, words(answer), answer.headers['content-type']], [200, '{"ok":true}', 'application/json'], url)
    const last = seen.at(-1)!
    assert.deepEqual([last.request, last.body], [`${method} /v1/help${target}`, passed])
    assert.deepEqual([last.headers['x-org-id'], last.headers.authorization], ['o', `Bearer ${APP_KEY}`])
    assert.equal(last.headers['x-user-id'], url.startsWith('/questions/') ? 'u1' : undefined)
  }
})

test('what is for staff', async (t) => {
  const { seen, client } = await fake(t)
  const cases: [string, string, unknown, unknown][] = [
    ['POST', '/questions', { ...QUESTION, kind: 'reply' }, { ...ASKED, kind: 'reply', user_id: 'u1' }],
    ['POST', '/questions', { ...QUESTION, kind: ['reply'] }, { ...ASKED, kind: ['reply'], user_id: 'u1' }],
    ['POST', `/questions/${ID}/decision`, { decision: 'used', text: 'Hi', by: 'boss' }, { decision: 'used', text: 'Hi', by: 'Sam' }],
    ['GET', '/report?days=7', undefined, null],
    ['POST', '/unanswered/close', { ids: [ID], by: 'boss' }, { ids: [ID], by: 'Sam' }],
  ]
  for (const [method, url, body, passed] of cases) {
    const before = seen.length
    assert.equal((await use(client, method, url, body, { name: 'Sam' })).status, 403, url)
    assert.equal(seen.length, before)
    assert.equal((await use(client, method, url, body, { name: 'Sam', staff: true })).status, 200, url)
    assert.deepEqual(seen.at(-1)?.body, passed)
  }
})

test('nothing else is passed on, not even for staff', async (t) => {
  const { seen, client } = await fake(t)
  const cases = ['GET /docs', 'PUT /docs', 'POST /docs', 'GET /../runs', 'GET /articles/../docs', 'GET /articles/%2e%2e/docs', 'GET /articles/%2E%2E%2Fdocs', 'GET /articles/..',
    'GET /articles/./x', `GET /articles/${'('.repeat(22_000)}`, 'GET /static/../docs', 'GET /static/x.py', `GET /questions/${ID}/../../../runs`, `GET /questions/${ID}%0a`, 'GET /questions/x',
    `DELETE /questions/${ID}`, `GET /questions/${ID}/rating`, `POST /questions/${ID}/rating/x`, 'GET /questions', 'POST /config', 'GET ', 'GET /articles/%', 'get /report',
    'GET https://elsewhere.example/config']
  for (const one of cases) {
    const [method = '', url = ''] = one.split(' ')
    assert.equal((await use(client, method, url, {}, { staff: true })).status, 404, one)
  }
  assert.equal(seen.length, 0)
})

test('wrong requests', async (t) => {
  const { seen, client } = await fake(t)
  const cases: [Uint8Array | undefined, string, number][] = [[undefined, '', 422], [Buffer.from('[1]'), '', 422], [Buffer.from([255]), '', 422],
    [Buffer.alloc(300_000, 'x'), '', 413], ...['nan', '-1', '999', 'x', ''].map((wait): [Uint8Array, string, number] => [Buffer.from('{}'), `?wait=${wait}`, 422])]
  for (const [body, query, status] of cases) assert.equal((await use(client, 'POST', `/questions${query}`, body)).status, status, query)
  assert.equal(seen.length, 0)
})

test('words and lists that are too much', async (t) => {
  const { seen, client } = await fake(t)
  assert.equal((await use(client, 'GET', `/search?q=${'a'.repeat(2001)}`)).status, 422)
  const deep = Buffer.from(`{"history": ${'['.repeat(100_000)}${']'.repeat(100_000)}}`)
  assert.equal((await use(client, 'POST', '/questions', deep)).status, 422)
  assert.equal(seen.length, 0)
})

test('who it is has to be known, or the service would show a question to anybody of the company', async (t) => {
  const { seen, client } = await fake(t)
  for (const wrong of [{ user: undefined }, { user: null }, { user: '' }, { user: 'a b' }, { user: 'a\n' }, { org: undefined }, { org: null }, { org: '' }, { staff: undefined },
    { staff: 'no' }, { staff: 1 }, { name: '' }, { name: 'a\nb' }, { name: 'a'.repeat(121) }]) {
    await assert.rejects(use(client, 'GET', `/questions/${ID}`, undefined, wrong as Partial<HelpRequest>), TypeError, JSON.stringify(wrong))
  }
  assert.equal(seen.length, 0)
})

test('what the browser gets to see', async (t) => {
  const logged = t.mock.method(console, 'error', () => {})
  const cases: [number, number][] = [[200, 200], [404, 404], [409, 409], [422, 422], [429, 429], [401, 502], [403, 502], [500, 502], [302, 502]]
  const { client } = await fake(t, (n) => [cases[n - 1]![0], { error: 'why' }, { location: 'https://elsewhere.example', 'x-inside': '1' }])
  for (const [, shown] of cases) {
    const answer = await use(client, 'GET', '/config')
    assert.equal(answer.status, shown)
    assert.deepEqual(Object.keys(answer.headers), ['content-type', 'cache-control', 'x-content-type-options'])
    assert.equal(words(answer).includes('why'), shown !== 502)
  }
  assert.equal(logged.mock.callCount(), 4)
  const gone = new Client({ url: `http://127.0.0.1:${await freePort()}`, appKey: APP_KEY })
  assert.equal((await use(gone, 'GET', '/config')).status, 502)
})

test('the pages\' code comes as it is', async (t) => {
  const { client } = await fake(t, () => [200, 'let é', { 'content-type': 'text/javascript; charset=utf-8', 'cache-control': 'public, max-age=300' }])
  const answer = await use(client, 'GET', '/static/widget.js')
  assert.deepEqual([words(answer), answer.headers['content-type'], answer.headers['cache-control']], ['let é', 'text/javascript; charset=utf-8', 'public, max-age=300'])
})

test('documents are sent only when they are new', async (t) => {
  const docs = { revision: '1', articles: 1, sections: 2, synced_at: 'now' }
  const { seen, client } = await fake(t, (n) => [200, n < 3 ? docs : n === 3 ? { ...docs, revision: '2', changed: true, embedded: 1 } : { ok: true }])
  const pages = [{ slug: 'Farming', title: 'Farming', url: '/Farming', markdown: '# Farming' }]
  assert.equal((await client.help.sync({ revision: '1', sectionUrl: '{url}#{anchor}', pages })).changed, false)
  assert.deepEqual(await client.help.sync({ revision: '2', sectionUrl: '{url}#{anchor}', imageUrl: '/i/{name}', pages }),
    { revision: '2', articles: 1, sections: 2, syncedAt: 'now', changed: true })
  assert.deepEqual(seen.map((s) => s.request), ['GET /v1/help/docs', 'GET /v1/help/docs', 'PUT /v1/help/docs'])
  assert.deepEqual(seen[2]?.body, { revision: '2', section_url: '{url}#{anchor}', image_url: '/i/{name}', pages })
  assert.equal(seen[2]?.headers['x-org-id'], undefined)
  await assert.rejects(client.help.docs(), ServiceError)
})
