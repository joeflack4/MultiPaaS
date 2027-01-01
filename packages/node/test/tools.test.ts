import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { inspect } from 'node:util'
import { type } from 'arktype'
import express from 'express'
import { Refused, Tools, expressHandler, fetchHandler, memoryOnce, type ArgumentsSchema, type Fact } from 'multipaas'
import * as v from 'valibot'
import { z } from 'zod'
import { PASS_KEY, call, listening } from './helpers.ts'

const errors: unknown[] = []
const make = () => new Tools({ client: 'shop', passKey: PASS_KEY, once: memoryOnce(), onError: (error) => errors.push(error) })

test('two identical calls at the same time make one change', async () => {
  let made = 0, finish = () => {}
  const tools = make().change('refund_order', async () => {
    made++
    await new Promise<void>((resolve) => (finish = resolve))
    return { made }
  })
  const first = tools.handle(call('refund_order', {}))
  const second = await tools.handle(call('refund_order', {}))
  assert.equal(second.status, 503) // Not a 4xx: the first one may still make the change
  finish()
  assert.deepEqual(await first, { status: 200, answer: { made: 1 } })
  assert.deepEqual(await tools.handle(call('refund_order', {})), { status: 200, answer: { made: 1 } })
  assert.equal(made, 1)
})

test('a change whose end is unknown is not tried again', async () => {
  let tries = 0
  const tools = make().change('refund_order', () => {
    tries++
    throw new Error('lost the connection to the bank, card 4242')
  })
  for (const expected of [500, 503, 503]) {
    const { status, answer } = await tools.handle(call('refund_order', {}))
    assert.equal(status, expected)
    assert.doesNotMatch(String(answer['error']), /bank|4242/)
  }
  assert.equal(tries, 1)
})

test('Refused is a 4xx, and the change can be tried again', async () => {
  let tries = 0
  const tools = make().change('refund_order', () => {
    if (!tries++) throw new Refused('Not yet')
    return { ok: true }
  })
  assert.deepEqual(await tools.handle(call('refund_order', {})), { status: 422, answer: { error: 'Not yet' } })
  assert.equal((await tools.handle(call('refund_order', {}))).status, 200)
})

test('names and keys such as __proto__ and constructor fool nothing', async () => {
  let seen: Record<string, unknown> = {}
  const tools = make().read('find_order', (args) => ((seen = args), {}))
  for (const name of ['__proto__', 'constructor', 'toString', 'nothing', 'finish']) {
    assert.equal((await tools.handle(call(name, {}))).status, 404, name)
    assert.equal((await tools.handle(call('evidence', { tool: name, arguments: {} }))).status, 422, name)
  }
  const sent = '{"arguments": {"__proto__": {"admin": true}, "constructor": "x", "deep": {"__proto__": {"admin": true}}}}'
  assert.equal((await tools.handle(call('find_order', null, { sent }))).status, 200)
  const copy: { admin?: unknown } = Object.assign({}, seen, Object.assign({}, seen['deep']))
  assert.equal(copy.admin, undefined)
  assert.deepEqual(Object.keys(seen), ['constructor', 'deep'])
  assert.throws(() => make().read('__proto__', () => ({})), TypeError)
  make().read('constructor', () => ({}))
})

test('requests and answers have limits', async () => {
  let ran = 0
  const tools = make().read('big', () => ({ text: 'é'.repeat(40_000) })).read('list', (() => []) as never).read('nothing', (() => {}) as never)
    .change('change_big', () => (ran++, { text: 'x'.repeat(70_000) })).read('find', () => (ran++, {}))
  for (const name of ['big', 'list', 'nothing']) assert.equal((await tools.handle(call(name, {}))).status, 500, name)
  assert.equal((await tools.handle(call('change_big', {}))).status, 500)
  assert.equal((await tools.handle(call('change_big', {}))).status, 503)
  assert.equal(ran, 1)
  assert.equal((await tools.handle(call('find', { text: 'x'.repeat(70_000) }))).status, 413)
  for (const sent of ['{', '[]', '{"arguments": []}', '{}']) assert.equal((await tools.handle(call('find', null, { sent }))).status, 422, sent)
  assert.equal(ran, 1)
  await assert.rejects(tools.handle({ ...call('find', {}), body: { arguments: {} } as never }), TypeError)
})

test('evidence and check', async () => {
  const facts = [{ check: 'It exists', ok: true, detail: 'Yes' }]
  const tools = make().change('refund_order', () => ({})).evidence('refund_order', ({ order }, { org }) => (order === '1' && org === 'org1' ? facts : []))
    .check(({ outcome }, { run }) => ({ confirmed: outcome === 'done' && run === 'run1' }))
  assert.deepEqual((await tools.handle(call('evidence', { tool: 'refund_order', arguments: { order: '1' } }))).answer, { evidence: facts })
  assert.deepEqual((await tools.handle(call('check', { outcome: 'done' }))).answer, { confirmed: true })
  assert.equal((await make().handle(call('check', {}))).status, 404)
  assert.equal((await tools.handle(call('check', {}))).status, 422)
  assert.equal((await tools.handle(call('evidence', { tool: 'refund_order' }))).status, 422)
})

const schemas: [string, ArgumentsSchema][] = [
  ['Zod', z.object({ order: z.string(), items: z.array(z.object({ count: z.number() })).default([]) })],
  ['Valibot', v.object({ order: v.string(), items: v.optional(v.array(v.object({ count: v.number() })), []) })],
  ['ArkType', type({ order: 'string', items: type({ count: 'number' }).array().default(() => []) })],
]
for (const [name, schema] of schemas) {
  test(`arguments are checked with ${name}, and the model reads what is wrong`, async () => {
    const seen: object[] = []
    const keep = (args: object) => (seen.push(args), {})
    const tools = make().read('find_order', schema, keep).change('refund_order', schema, keep).evidence('refund_order', (args) => (seen.push(args), []))
    const wrong = { order: 7, items: [{ count: 'two' }] }
    const why = /^Wrong arguments: .*order.*items\.0\.count/
    for (const tool of ['find_order', 'refund_order']) {
      const { status, answer } = await tools.handle(call(tool, wrong))
      assert.equal(status, 422)
      assert.match(String(answer['error']), why)
    }
    // For evidence it's a fact against it: the service passes those on to the model, and not the reason of a 4xx
    const { status, answer } = await tools.handle(call('evidence', { tool: 'refund_order', arguments: wrong }))
    const [fact] = answer['evidence'] as Fact[]
    assert.deepEqual([status, fact?.ok], [200, false])
    assert.match(String(fact?.detail), why)
    assert.deepEqual(seen, [])
    // The same key as the refused one: nothing was changed, so it can be tried again
    assert.equal((await tools.handle(call('refund_order', { order: '1' }))).status, 200)
    assert.equal((await tools.handle(call('evidence', { tool: 'refund_order', arguments: { order: '1' } }))).status, 200)
    assert.deepEqual(seen, [{ order: '1', items: [] }, { order: '1', items: [] }])
  })
}

test('a change that was made is never answered with a 4xx, also when its schema is stricter now', async () => {
  const once = memoryOnce()
  const app = (schema: ArgumentsSchema) => new Tools({ client: 'shop', passKey: PASS_KEY, once, onError: () => {} }).change('refund_order', schema, () => ({ ok: true }))
  const refund = call('refund_order', { order: '1' })
  assert.equal((await app(z.object({ order: z.string() })).handle(refund)).status, 200)
  assert.deepEqual(await app(z.object({ order: z.number() })).handle(refund), { status: 200, answer: { ok: true } })
})

test('a schema can be async, and one that breaks is a 500', async () => {
  const later = z.object({ order: z.string().refine(async (order) => order === '1', 'No such order') })
  const breaks = z.object({ order: z.string().transform(() => { throw new Error('secret words') }) })
  const list = z.object({}).transform(() => [1])
  const tools = make().read('later', later, (args) => args).read('breaks', breaks, () => ({})).read('list', list, () => ({}))
  assert.equal((await tools.handle(call('later', { order: '1' }))).status, 200)
  assert.deepEqual(await tools.handle(call('later', { order: '2' })), { status: 422, answer: { error: 'Wrong arguments: order: No such order' } })
  assert.deepEqual(await tools.handle(call('breaks', { order: '1' })), { status: 500, answer: { error: 'Something went wrong in the app' } })
  assert.equal((await tools.handle(call('list', {}))).status, 500)
})

test('a schema that breaks leaves the change free', async () => {
  let broken = true
  const told: unknown[] = []
  const schema = z.object({ order: z.string().transform((order) => { if (broken) throw new Error('secret words'); return order }) })
  const tools = new Tools({ client: 'shop', passKey: PASS_KEY, once: memoryOnce(), onError: (error) => told.push(error) }).change('refund', schema, (args) => args)
  assert.deepEqual(await tools.handle(call('refund', { order: '1' })), { status: 422, answer: { error: "The arguments couldn't be checked" } })
  assert.equal(told.length, 1)
  broken = false
  assert.deepEqual(await tools.handle(call('refund', { order: '1' })), { status: 200, answer: { order: '1' } })
})

test('mistakes are found when the tools are set up, and the key is never shown', () => {
  assert.throws(() => new Tools({ client: 'shop', passKey: 'short' }), TypeError)
  assert.throws(() => new Tools({ client: 'shop', passKey: PASS_KEY }).change('refund_order', () => ({})), /once/)
  assert.throws(() => make().read('check', () => ({})), TypeError)
  assert.throws(() => make().read('a', () => ({})).read('a', () => ({})), TypeError)
  assert.throws(() => make().read('a', type({ order: 'string' }) as never), /no function/) // ArkType's schemas are functions
  assert.throws(() => make().read('a', { order: 'string' } as never, () => ({})), /Standard Schema/)
  assert.throws(() => make().evidence('refund_order' as never, () => []), /no tool named refund_order/)
  assert.throws(() => make().read('a', () => ({})).evidence('a', () => []).evidence('a', () => []), /already/)
  const tools = make()
  assert.doesNotMatch(inspect(tools, { depth: 9, showHidden: true }) + JSON.stringify(tools), new RegExp(PASS_KEY))
})

test('by default only the kind of an error is logged', async (t) => {
  const log = t.mock.method(console, 'error', () => {})
  const tools = new Tools({ client: 'shop', passKey: PASS_KEY }).read('find', () => { throw new TypeError('secret words') })
  await tools.handle(call('find', {}))
  assert.equal(log.mock.calls[0]?.arguments.join(), 'multipaas: find failed (TypeError)')
})

test('a broken error handler changes nothing', async (t) => {
  t.mock.method(console, 'error', () => {})
  const tools = new Tools({ client: 'shop', passKey: PASS_KEY, onError: () => { throw new Error() } }).read('find', () => { throw new Error() })
  assert.equal((await tools.handle(call('find', {}))).status, 500)
})

const send = (url: string, { tool, authorization, body }: ReturnType<typeof call>) =>
  fetch(`${url}/${tool}`, { method: 'POST', body, headers: { authorization, 'content-type': 'application/json' } })

// The body is checked as it arrived, so odd spacing and non-ASCII have to survive the adapter
const odd = () => call('find_order', null, { sent: '{ "arguments" : {"note": "caf\\u00e9 é"} }' })
const notes = () => make().read('find_order', ({ note }) => ({ note }))

test('the Express adapter', async (t) => {
  const app = express()
  app.post('/raw/:tool', express.raw({ type: '*/*', limit: '64kb' }), expressHandler(notes()))
  app.post('/json/:tool', express.json(), expressHandler(notes()))
  const server = createServer(app)
  const url = await listening(server)
  t.after(() => server.close())
  t.mock.method(console, 'error', () => {})
  const right = await send(`${url}/raw`, odd())
  assert.deepEqual([right.status, await right.json()], [200, { note: 'café é' }])
  assert.equal((await send(`${url}/raw`, { ...odd(), authorization: 'Bearer a.b.c' })).status, 401)
  assert.equal((await send(`${url}/json`, odd())).status, 500)
})

test('the standard Request and Response adapter', async () => {
  const handle = fetchHandler(notes())
  const request = ({ authorization, body }: ReturnType<typeof call>, method = 'POST') =>
    new Request('https://app.example/agent-tools/find_order?x=1', { method, headers: { authorization }, ...(method === 'POST' && { body }) })
  const right = await handle(request(odd()))
  assert.deepEqual([right.status, await right.json()], [200, { note: 'café é' }])
  assert.equal((await handle(request(odd(), 'GET'))).status, 405)
  assert.equal((await handle(request({ ...odd(), body: Buffer.alloc(70_000) }))).status, 413)
})

test('a pass can be replayed until it expires, and only `once` limits that', async (t) => {
  let reads = 0, changes = 0, refusals = 0
  const app = () =>
    new Tools({ client: 'shop', passKey: PASS_KEY, once: memoryOnce() })
      .read('look', () => ({ read: ++reads }))
      .change('refund_order', () => ({ refunds: ++changes }))
      .change('cancel_order', () => {
        if (!refusals++) throw new Refused("It's too early")
        return { cancelled: true }
      })
  const tools = app()
  // The same pass each time
  const look = call('look', {}), refund = call('refund_order', {}), cancel = call('cancel_order', {}, { claims: { key: 'other' } })
  assert.deepEqual([(await tools.handle(look)).answer, (await tools.handle(look)).answer], [{ read: 1 }, { read: 2 }])
  assert.deepEqual([(await tools.handle(refund)).answer, (await tools.handle(refund)).answer], [{ refunds: 1 }, { refunds: 1 }])
  assert.deepEqual([(await tools.handle(cancel)).status, (await tools.handle(cancel)).status], [422, 200])
  // An app that forgot its keys, or a second copy that doesn't share them, makes the change again
  assert.deepEqual((await app().handle(refund)).answer, { refunds: 2 })
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() + 61_000 })
  for (const one of [look, refund, cancel]) assert.equal((await tools.handle(one)).status, 401)
})
