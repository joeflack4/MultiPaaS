// One full run against the real service with its mock model, using the example shop. PYTHON names a Python with the
// service's packages. Skipped without one, unless REQUIRE_SERVICE is set.
import assert from 'node:assert/strict'
import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createServer, type Server } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { after, before, describe, test } from 'node:test'
import { fileURLToPath } from 'node:url'
import pg from 'pg'
import { Client, ConflictError, InvalidError, KeyError, NotFoundError, TooManyError, type Run, type StartOptions } from 'multipaas'
import { makeShop } from '../examples/shop.ts'
import { APP_KEY, PASS_KEY, freePort, listening } from './helpers.ts'

const root = fileURLToPath(new URL('../../..', import.meta.url))
const python = process.env.PYTHON ?? 'python3'
const found = spawnSync(python, ['-W', 'ignore', '-c', 'import agent_service.app'], { cwd: root }).status === 0
if (!found && process.env.REQUIRE_SERVICE) throw new Error("PYTHON doesn't have the service's packages")

/** Starts the service, and waits until it's up. */
async function serve(url: string, settings: Record<string, string>): Promise<ChildProcess> {
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => !name.startsWith('AGENTS_')))
  const service = spawn(python, ['-W', 'ignore', '-m', 'agent_service'], { cwd: root, env: { ...env, ...settings }, stdio: 'ignore' })
  for (let i = 0; !(await fetch(`${url}/api/health`).then((r) => r.ok, () => false)); i++) {
    if (i > 150 || service.exitCode !== null) throw new Error('The service did not start')
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  return service
}

describe('with the real service', { skip: !found && "no Python with the service's packages" }, () => {
  let service: ChildProcess, server: Server, shop: ReturnType<typeof makeShop>, url: string

  before(async () => {
    shop = makeShop(PASS_KEY)
    server = createServer(shop.app)
    const tools = await listening(server)
    const port = await freePort()
    url = `http://127.0.0.1:${port}`
    const settings = { PORT: String(port), AGENTS_CLIENT: 'shop', AGENTS_AGENTS_FILE: 'examples/shop/agents.json',
      AGENTS_TOOLS_URL: `${tools}/agent-tools`, AGENTS_APP_KEY: APP_KEY, AGENTS_PASS_KEY: PASS_KEY, AGENTS_RUNS_PER_MINUTE: '4' }
    service = await serve(url, settings)
  })
  after(() => {
    service.kill()
    server.close()
    server.closeAllConnections()
  })

  const start = (client: Client, requestId: string, more?: Partial<StartOptions>): Promise<Run> =>
    client.start('demo-shop', { requestId, agent: 'support', userId: 'sam', message: 'Order 1001 arrived broken', wait: 30, ...more })

  test('one run can make a tool stricter', async () => {
    const client = new Client({ url, appKey: APP_KEY })
    const run = await start(client, 'r0', { tools: { find_order: 'ask' } })
    assert.deepEqual([run.tools, run.approval?.tool], [{ find_order: 'ask' }, 'find_order'])
    assert.equal((await client.stop('demo-shop', run.id, { by: 'sam', wait: 10 })).status, 'stopped')
  })

  test('a full run: look up, ask a person, refund once, confirm', async () => {
    const client = new Client({ url, appKey: APP_KEY })
    let run = await start(client, 'r1')
    assert.ok(run.status === 'waiting_for_approval')
    assert.deepEqual(run.approval.evidence.map((fact) => fact.ok), [true, true, true])
    assert.equal(shop.orders.get('1001')?.refunded, 0)
    assert.equal((await start(client, 'r1')).id, run.id)
    await assert.rejects(start(client, 'r1', { message: 'Something else' }), ConflictError)

    const approve = { approvalId: run.approval.id, approve: true, by: 'sam', wait: 30 }
    run = await client.decide('demo-shop', run.id, approve)
    assert.deepEqual([run.status, run.outcome, run.confirmed], ['done', 'done', true])
    assert.equal(shop.orders.get('1001')?.refunded, 24.5)
    await assert.rejects(client.decide('demo-shop', run.id, approve), ConflictError)
    assert.equal((await client.get('demo-shop', run.id)).answer, run.answer)
    assert.equal((await client.recent('demo-shop'))[0]?.id, run.id)
    assert.equal((await client.stop('demo-shop', run.id, { by: 'sam' })).status, 'done')

    // Another company and another user have nothing to delete
    assert.equal(await client.deleteRuns('other-shop', { all: true }), 0)
    assert.equal(await client.deleteRuns('demo-shop', { userId: 'kim' }), 0)
    assert.ok(await client.deleteRuns('demo-shop', { userId: 'sam' }) >= 1)
    const gone = await client.get('demo-shop', run.id)
    assert.ok(gone.textDeletedAt)
    assert.deepEqual([gone.status, gone.userId, gone.message, gone.answer, gone.steps], ['done', '', '', null, []])
  })

  test('its errors', async () => {
    const client = new Client({ url, appKey: APP_KEY })
    const { id } = (await client.recent('demo-shop'))[0]!
    await assert.rejects(client.get('other-shop', id), NotFoundError)
    await assert.rejects(start(client, 'r2', { agent: 'nobody' }), NotFoundError)
    await assert.rejects(start(client, 'r2', { message: '' }), (error: unknown) => error instanceof InvalidError && /message/.test(error.fields?.[0] ?? ''))
    await assert.rejects(new Client({ url, appKey: PASS_KEY }).recent('demo-shop'), KeyError)
    await assert.rejects(client.dashboardLink({ userId: 'sam', role: 'viewer' }), NotFoundError) // Both are off here
    await assert.rejects(client.checkAlerts(), NotFoundError)
    await assert.rejects(async () => {
      for (let i = 0; i < 6; i++) await start(client, `many-${i}`, { wait: 0 })
    }, TooManyError)
  })

  test('the example runs as a person would run it', async () => {
    const env: NodeJS.ProcessEnv = { ...process.env, PYTHON: python, PORT: String(await freePort()), SERVICE_PORT: String(await freePort()) }
    for (const name of Object.keys(env)) if (name.startsWith('AGENTS_')) delete env[name]
    const example = spawn('bash', ['examples/run.sh'], { cwd: fileURLToPath(new URL('..', import.meta.url)), env, stdio: ['pipe', 'pipe', 'ignore'] })
    let shown = ''
    example.stdout.on('data', (part: Buffer) => {
      shown += part
      if (part.includes('Approve?')) example.stdin.end('y\n')
    })
    assert.equal(await new Promise((resolve) => example.on('close', resolve)), 0, shown)
    assert.match(shown, /done, done, confirmed: true/)
  })
})

const database = process.env.TEST_DATABASE_URL
async function hasVectors(): Promise<boolean> {
  const db = new pg.Client({ connectionString: database })
  await db.connect()
  const { rowCount } = await db.query("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
  await db.end()
  return rowCount === 1
}

test('the help assistant, a dashboard link and alerts, with the real service', { skip: !found || !database ? 'no service or TEST_DATABASE_URL' : false }, async (t) => {
  if (!(await hasVectors())) return t.skip('this Postgres has no pgvector')
  const folder = mkdtempSync(join(tmpdir(), 'multipaas-'))
  t.after(() => rmSync(folder, { recursive: true }))
  const helpFile = join(folder, 'help.json')
  writeFileSync(helpFile, JSON.stringify({ app: 'Block Game', about: 'Questions about Block Game, a game of blocks and farms.', refusal: 'Only Block Game.',
    greeting: 'Hi!', suggestions: [], public_url: 'https://game.example/', reply: { sign_off: 'The Block team' }, samples: [] }))
  const port = await freePort(), url = `http://127.0.0.1:${port}`
  const service = await serve(url, { PORT: String(port), AGENTS_CLIENT: 'game', AGENTS_AGENTS_FILE: 'examples/shop/agents.json', AGENTS_TOOLS_URL: 'http://127.0.0.1:1/tools',
    AGENTS_APP_KEY: APP_KEY, AGENTS_PASS_KEY: PASS_KEY, AGENTS_DATABASE_URL: database!, AGENTS_HELP_FILE: helpFile, AGENTS_DASHBOARD_URL: url,
    AGENTS_DASHBOARD_FROM_APP: 'viewer', AGENTS_ALERT_URL: 'http://127.0.0.1:1/alerts', AGENTS_ALERT_KIND: 'json' })
  t.after(() => service.kill())
  const client = new Client({ url, appKey: APP_KEY })

  const link = await client.dashboardLink({ userId: 'sam', role: 'viewer' })
  assert.ok(link.url.startsWith(`${url}/dashboard/#enter=`) && link.seconds > 0)
  assert.ok(Array.isArray((await client.checkAlerts()).notSent))

  const documents = { revision: randomBytes(6).toString('hex'), sectionUrl: '{url}#{anchor}',
    pages: [{ slug: 'Farming', title: 'Farming', url: '/Farming', markdown: '# Farming\n\nSeeds come from grass.' },
      { slug: '/docs/intro', title: 'Intro', url: '/docs/intro', markdown: '# Intro\n\nWelcome.' }] }
  assert.equal((await client.help.sync(documents)).changed, true)
  assert.equal((await client.help.sync(documents)).changed, false)

  const org = `help-${randomBytes(6).toString('hex')}`
  const ask = async (method: string, path: string, sent?: object, who: { user?: string; staff?: boolean } = {}): Promise<[number, Record<string, unknown>]> => {
    const { status, body } = await client.help.handle({ method, url: path, body: sent && Buffer.from(JSON.stringify(sent)), org, user: 'u1', staff: false, name: 'Sam', ...who })
    return [status, JSON.parse(new TextDecoder().decode(body)) as Record<string, unknown>]
  }
  assert.equal((await ask('GET', '/config'))[1]['app'], 'Block Game')
  assert.equal((await ask('GET', '/search?q=seeds'))[0], 200)
  assert.deepEqual([(await ask('GET', '/articles/Farming'))[0], (await ask('GET', '/articles/Nothing'))[0]], [200, 404])
  assert.equal((await ask('GET', `/articles/${encodeURIComponent('/docs/intro')}`))[1]['slug'], '/docs/intro')
  const [status, asked] = await ask('POST', '/questions?wait=20', { request_id: 'r1', question: 'Where do seeds come from?', user_id: 'boss' })
  assert.deepEqual([status, asked['status']], [200, 'done'])
  const mine = `/questions/${asked['id']}`
  assert.deepEqual([(await ask('GET', mine))[0], (await ask('GET', mine, undefined, { user: 'u2' }))[0]], [200, 404])
  assert.equal((await ask('POST', `${mine}/rating`, { helpful: true }))[1]['helpful'], true)
  const [, draft] = await ask('POST', '/questions?wait=20', { request_id: 'r2', question: 'Where are seeds?', kind: 'reply' }, { staff: true })
  const [, decided] = await ask('POST', `/questions/${draft['id']}/decision`, { decision: 'edited', text: 'In grass', by: 'boss' }, { staff: true })
  assert.equal(decided['decided_by'], 'Sam')
  assert.equal((await ask('GET', '/report?days=7', undefined, { staff: true }))[0], 200)
  assert.equal(await client.deleteRuns(org, { all: true }), 2)
})
