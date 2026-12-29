import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { after, before, mock, test } from 'node:test'
import { Tools, memoryOnce, type Context } from 'multipaas'
import { PASS_KEY, call } from './helpers.ts'

interface Contract {
  client: string
  key: string
  now: number
  right_use: Record<string, string>
  cases: { name: string; tool: string; token: string | null; body: string; accept: boolean }[]
}
const contract = JSON.parse(readFileSync(new URL('../../../contract/passes.json', import.meta.url), 'utf8')) as Contract

before(() => mock.timers.enable({ apis: ['Date'], now: contract.now * 1000 }))
after(() => mock.timers.reset())

for (const one of contract.cases) {
  test(`contract: ${one.name}`, async () => {
    let seen: Context | undefined
    const use = (_: unknown, context: Context) => ((seen = context), {})
    const tools = new Tools({ client: contract.client, passKey: contract.key, once: memoryOnce() }).change('refund_order', use).read('find_order', use)
    const authorization = one.token ? `Bearer ${one.token}` : ''
    const { status } = await tools.handle({ tool: one.tool, authorization, body: Buffer.from(one.body) })
    assert.equal(status, one.accept ? 200 : 401)
    if (!one.accept) return assert.equal(seen, undefined)
    const { sub: user, tool: _, ...rest } = contract.right_use
    assert.deepEqual(seen, { ...rest, user })
  })
}

const tools = () => new Tools({ client: 'shop', passKey: PASS_KEY }).read('find_order', () => ({}))

test('a pass is refused at exp, and accepted just before', async () => {
  const at = async (exp: number) => (await tools().handle(call('find_order', {}, { claims: { exp } }))).status
  assert.equal(await at(contract.now), 401)
  assert.equal(await at(contract.now + 0.001), 200)
})

test('other things that are wrong', async () => {
  const good = call('find_order', {})
  const wrong = [
    call('find_order', {}, { header: { alg: 'HS256', crit: ['x'] } }),
    call('find_order', {}, { header: { alg: 'hs256' } }),
    call('find_order', {}, { claims: { aud: ['shop'] } }),
    call('find_order', {}, { claims: { org: '' } }),
    call('find_order', {}, { claims: { exp: null } }),
    { ...good, authorization: undefined },
    { ...good, authorization: `${good.authorization}=` },
    { ...good, authorization: `${good.authorization}.x` },
    { ...good, authorization: good.authorization.replace('Bearer ', 'Basic ') },
    { ...good, authorization: `Bearer ${'a'.repeat(100_000)}` },
  ]
  for (const one of wrong) assert.equal((await tools().handle(one)).status, 401)
  assert.equal((await tools().handle(good)).status, 200)
})
