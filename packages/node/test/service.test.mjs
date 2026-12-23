// One full run against the real service with its mock model, using the example shop. PYTHON names a Python with the
// service's packages. Skipped without one, unless REQUIRE_SERVICE is set.
import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { createServer } from 'node:http'
import { after, before, describe, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { Client, ConflictError, KeyError, InvalidError, NotFoundError, TooManyError } from '../dist/index.js'
import { makeShop } from '../examples/shop.mjs'
import { APP_KEY, PASS_KEY, freePort, listening } from './helpers.mjs'

const root = fileURLToPath(new URL('../../..', import.meta.url))
const python = process.env.PYTHON ?? 'python3'
const found = spawnSync(python, ['-W', 'ignore', '-c', 'import agent_service.app'], { cwd: root }).status === 0
if (!found && process.env.REQUIRE_SERVICE) throw new Error("PYTHON doesn't have the service's packages")

describe('with the real service', { skip: !found && "no Python with the service's packages" }, () => {
  let service, server, shop, url

  before(async () => {
    shop = makeShop(PASS_KEY)
    server = createServer(shop.app)
    const tools = await listening(server)
    const port = await freePort()
    url = `http://127.0.0.1:${port}`
    const settings = { PORT: String(port), AGENTS_CLIENT: 'shop', AGENTS_AGENTS_FILE: 'examples/shop/agents.json',
      AGENTS_TOOLS_URL: `${tools}/agent-tools`, AGENTS_APP_KEY: APP_KEY, AGENTS_PASS_KEY: PASS_KEY, AGENTS_RUNS_PER_MINUTE: '4' }
    const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => !name.startsWith('AGENTS_')))
    service = spawn(python, ['-W', 'ignore', '-m', 'agent_service'], { cwd: root, env: { ...env, ...settings }, stdio: 'ignore' })
    for (let i = 0; !(await fetch(`${url}/api/health`).then((r) => r.ok, () => false)); i++) {
      if (i > 150 || service.exitCode !== null) throw new Error('The service did not start')
      await new Promise((resolve) => setTimeout(resolve, 200))
    }
  })
  after(() => {
    service?.kill()
    server.close()
    server.closeAllConnections()
  })

  const start = (client, requestId, more) =>
    client.start('demo-shop', { requestId, agent: 'support', userId: 'sam', message: 'Order 1001 arrived broken', wait: 30, ...more })

  test('one run can make a tool stricter', async () => {
    const client = new Client({ url, appKey: APP_KEY })
    const run = await start(client, 'r0', { tools: { find_order: 'ask' } })
    assert.deepEqual([run.tools, run.approval.tool], [{ find_order: 'ask' }, 'find_order'])
    assert.equal((await client.stop('demo-shop', run.id, { by: 'sam', wait: 10 })).status, 'stopped')
  })

  test('a full run: look up, ask a person, refund once, confirm', async () => {
    const client = new Client({ url, appKey: APP_KEY })
    let run = await start(client, 'r1')
    assert.equal(run.status, 'waiting_for_approval')
    assert.deepEqual(run.approval.evidence.map((fact) => fact.ok), [true, true, true])
    assert.equal(shop.orders.get('1001').refunded, 0)
    assert.equal((await start(client, 'r1')).id, run.id)
    await assert.rejects(start(client, 'r1', { message: 'Something else' }), ConflictError)

    const approve = { approvalId: run.approval.id, approve: true, by: 'sam', wait: 30 }
    run = await client.decide('demo-shop', run.id, approve)
    assert.deepEqual([run.status, run.outcome, run.confirmed], ['done', 'done', true])
    assert.equal(shop.orders.get('1001').refunded, 24.5)
    await assert.rejects(client.decide('demo-shop', run.id, approve), ConflictError)
    assert.equal((await client.get('demo-shop', run.id)).answer, run.answer)
    assert.equal((await client.recent('demo-shop'))[0].id, run.id)
    assert.equal((await client.stop('demo-shop', run.id, { by: 'sam' })).status, 'done')
  })

  test('its errors', async () => {
    const client = new Client({ url, appKey: APP_KEY })
    const { id } = (await client.recent('demo-shop'))[0]
    await assert.rejects(client.get('other-shop', id), NotFoundError)
    await assert.rejects(start(client, 'r2', { agent: 'nobody' }), NotFoundError)
    await assert.rejects(start(client, 'r2', { message: '' }), (error) => error instanceof InvalidError && /message/.test(error.fields[0]))
    await assert.rejects(new Client({ url, appKey: PASS_KEY }).recent('demo-shop'), KeyError)
    await assert.rejects(async () => {
      for (let i = 0; i < 6; i++) await start(client, `many-${i}`, { wait: 0 })
    }, TooManyError)
  })

  test('the example runs as a person would run it', async () => {
    const env = { ...process.env, PYTHON: python, PORT: String(await freePort()), SERVICE_PORT: String(await freePort()) }
    for (const name of Object.keys(env)) if (name.startsWith('AGENTS_')) delete env[name]
    const example = spawn('bash', ['examples/run.sh'], { cwd: fileURLToPath(new URL('..', import.meta.url)), env, stdio: ['pipe', 'pipe', 'ignore'] })
    let shown = ''
    example.stdout.on('data', (part) => {
      shown += part
      if (part.includes('Approve?')) example.stdin.end('y\n')
    })
    assert.equal(await new Promise((resolve) => example.on('close', resolve)), 0, shown)
    assert.match(shown, /done, done, confirmed: true/)
  })
})
